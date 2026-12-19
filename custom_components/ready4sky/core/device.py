"""Device/protocol implementation for Ready4Sky."""

from __future__ import annotations

import asyncio
from collections import deque
import time
from contextlib import asynccontextmanager
from enum import Enum
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Callable

from bleak import BleakError

from .ble_client import BLEReady4SkyClient, BusyConnectionError
from .capabilities import DEVICE_CAPABILITIES, UNKNOWN_CAPABILITIES, DeviceCapabilities
from .tracing import OPERATION_ID, get_logger, next_operation_id
from .protocol.errors import (
    CommandError,
    CommandOutcomeUnknown,
    CommandRejected,
    UnsupportedCommandError
)
from .protocol.session import ProtocolSession
from .protocol.observations import parse_statistics, parse_status, parse_version
from .protocol.result import ProtocolOperationResult, ProtocolStepOutcome
from .state_model import DeviceStateModel, ObservationSource
from .const import (
    CONF_MAX_TEMP,
    CONF_MIN_TEMP,
    MODE_BOIL,
    MODE_BOIL_AND_WARM,
    MODE_KEEP_WARM,
    MODE_LIGHT,
    STATUS_OFF,
    STATUS_ON,
)

_LOGGER = get_logger(__name__)

class Ready4SkyCommand(Enum):
    AUTH = 'ff'
    VERSION = '01'
    RUN_CURRENT_MODE = '03'  # sendOn
    STOP_CURRENT_MODE = '04'  # sendOff
    SET_STATUS_MODE = '05'  # sendMode
    GET_STATUS_MODE = '06'
    SET_DELAY = '08'
    APPLY_FAN_SPEED = '09'
    SET_COLOR = '32'  # sendSetLights
    GET_COLOR = '33'  # sendGetLights
    SET_BACKLIGHT_MODE = '37'  # sendUseBacklight
    SET_SOUND = '3c'
    SET_LOCK_BUTTONS = '3e'
    GET_STATISTICS_WATT = '47'
    GET_STARTS_COUNT = '50'
    SET_TIME = '6e'  # sendSync
    SET_IONIZATION = '1b'
    SET_TEMPERATURE = '0b'
    SET_TIME_COOKER = '0c'

    def __str__(self):
        return str(self.value)


class Ready4SkyDevice:
    def __init__(self, hass, addr, key, name=None):
        self.hass = hass
        self._type = None
        self._name = name
        self._mac = addr
        self._key = key
        self._use_backlight = None
        self._tgtemp = CONF_MIN_TEMP
        self._temp = None
        self._Watts: int | None = None
        self._times: int | None = None
        self._firmware_ver = None
        self._time_upd = '00:00'
        self._boiltime = '80'
        self._nightlight_brightness = 255
        self._rgb1 = (0, 0, 255)
        self._rgb2 = (255, 0, 0)
        self._mode = MODE_BOIL  # '00' - boil, '01' - heat to temp, '03' - backlight | for cooker 00 - heat after cook, 01 - off after cook | for fan 00-06 - speed
        self._status = '00'  # may be '00' - OFF or '02' - ON | for cooker 00 - off   01 - setup program   02 - on  04 - heat   05 - delayed start
        self._prog = '00'  # program
        self._sprog = '00'  # subprogram
        self._ph = 0  # program hours
        self._pm = 0  # program min
        self._th = 0  # timer hours
        self._tm = 0  # timer min
        self._ion = '00'  # 00 - off   01 - on
        self._conf_sound_on = False
        self._auth = False
        self.protocol = ProtocolSession()
        self._conn = BLEReady4SkyClient(
            hass=self.hass,
            mac=self._mac,
            key=self._key,
            name=self._name
        )
        self.state_model = DeviceStateModel()
        self._conn.set_session_callbacks(
            started=self.state_model.start_session,
            ended=self._end_session
        )
        self._available = False
        self._state_callback: Callable[[dict], None] | None = None
        self._op_lock = asyncio.Lock()
        self._user_waiting = 0
        self._user_waiting_lock = asyncio.Lock()
        self._update_counter = 0
        self._response_latencies_ms: deque[float] = deque(maxlen=128)
        self._response_count = 0
        self._response_timeout_total = 0
        self._response_missing_total = 0
        self._incomplete_response_total = 0
        self._last_response_command: str | None = None
        self._last_status_ts = 0.0
        self._background_read_times: dict[str, float] = {}
        self._clock_sync_required = True
        self._status_intervals: deque[float] = deque(maxlen=128)
        self._poll_skip_total = 0
        self._poll_outcome = "not_started"
        self._offline_streak = 0
        self._cold_mode = False
        self.initCallbacks()

    @property
    def logger(self):
        return _LOGGER

    def set_state_callback(self, callback: Callable[[dict], None] | None) -> None:
        self._state_callback = callback

    def export_state(self) -> dict:
        return {
            "button_lock": self.state_model.observed("button_lock").value if self.state_model.observed("button_lock") else None,
            "boiling_adjustment": self.state_model.observed("boiling_adjustment").value if self.state_model.observed("boiling_adjustment") else None,
            "type": self._type,
            "name": self._name,
            "mac": self._mac,
            "available": self._available,
            "target_temperature": self._tgtemp,
            "selected_target_temperature": (
                selected.value
                if (selected := self.state_model.observed("selected_target_temperature")) is not None
                else None
            ),
            "current_temperature": self._temp if self._available else None,
            "heater_runtime_seconds": (
                runtime.value
                if (runtime := self.state_model.observed("heater_runtime_seconds")) is not None
                else None
            ),
            "relay_cycles": (
                cycles.value
                if (cycles := self.state_model.observed("relay_cycles")) is not None
                else None
            ),
            "energy_wh": self._Watts,
            "times_started": self._times,
            "firmware_version": self._firmware_ver,
            "last_sync": self._time_upd,
            "nightlight_brightness": self._nightlight_brightness,
            "rgb1": self._rgb1,
            "rgb2": self._rgb2,
            "use_backlight": self._use_backlight,
            "mode": self._mode,
            "status": self._status,
            "program": self._prog,
            "subprogram": self._sprog,
            "program_hours": self._ph,
            "program_minutes": self._pm,
            "timer_hours": self._th,
            "timer_minutes": self._tm,
            "ionization": self._ion,
            "conf_sound_on": self._conf_sound_on,
            "auth": self._auth,
            "cold_mode": self._cold_mode,
            "last_status_ts": self._last_status_ts,
            "health": {
                **self._conn.health_snapshot(),
                **self.protocol_health_snapshot()
            }
        }

    def protocol_health_snapshot(self) -> dict:
        """
        Return bounded application response latency statistics
        """
        latencies = sorted(self._response_latencies_ms)

        def percentile(fraction: float) -> float | None:
            if not latencies:
                return None
            index = round((len(latencies) - 1) * fraction)
            return round(latencies[index], 1)

        return {
            "status_age_seconds": None if not self._last_status_ts else round(time.monotonic() - self._last_status_ts, 3),
            "status_stale": not self._last_status_ts or time.monotonic() - self._last_status_ts > (15 if self.is_active else 180),
            "status_update_intervals_seconds": list(self._status_intervals),
            "poll_skip_total": self._poll_skip_total,
            "poll_last_outcome": self._poll_outcome,
            "maintenance_last_success": dict(self._background_read_times),
            "response_count": self._response_count,
            "response_timeout_total": self._response_timeout_total,
            "response_missing_total": self._response_missing_total,
            "incomplete_response_total": self._incomplete_response_total,
            "response_latency_last_ms": None if not self._response_latencies_ms else round(
                self._response_latencies_ms[-1],
                1
            ),
            "response_latency_p50_ms": percentile(0.5),
            "response_latency_p95_ms": percentile(0.95),
            "last_response_command": self._last_response_command
        }

    def _push_state_update(self):
        if self._state_callback is not None:
            self._state_callback(self.export_state())

    def select_target_temperature(self, *, temperature: int) -> None:
        """
        Preserve the local heating preference separately from device telemetry
        """
        self.state_model.observe(
            values={"selected_target_temperature": int(temperature)},
            source=ObservationSource.LOCAL,
            received_at=time.monotonic(),
            session=None
        )
        self._push_state_update()

    def remember_target_temperature(
        self,
        *,
        temperature: int,
        source: ObservationSource = ObservationSource.LOCAL
    ) -> None:
        """
        Store a selected target without treating it as device telemetry
        """
        self._tgtemp = int(temperature)
        self.state_model.observe(
            values={"target_temperature": self._tgtemp},
            source=source,
            received_at=time.monotonic(),
            session=None
        )
        self._push_state_update()

    def remember_backlight_setting(
        self,
        *,
        enabled: bool,
        source: ObservationSource = ObservationSource.LOCAL
    ) -> None:
        """
        Store a write-only backlight setting with explicit provenance
        """
        self._use_backlight = bool(enabled)
        self.state_model.observe(
            values={"use_backlight": self._use_backlight},
            source=source,
            received_at=time.monotonic(),
            session=None
        )
        self._push_state_update()

    def _recommended_disconnect_delay(self) -> int:
        # Keep active programs connected for push telemetry and fast commands.
        # Idle devices should release single BLE radio earlier to avoid starvation
        # of peer devices in multi-device setups.
        return 300 if self.is_active else 45

    async def _has_user_waiting(self) -> bool:
        async with self._user_waiting_lock:
            return self._user_waiting > 0

    @asynccontextmanager
    async def _user_operation(self):
        wait_started = time.monotonic()
        async with self._user_waiting_lock:
            self._user_waiting += 1
            queue_len = self._user_waiting
        _LOGGER.debug("User operation queued for %s (queue=%s)", self._mac, queue_len)
        try:
            async with self._op_lock:
                waited = time.monotonic() - wait_started
                if waited > 0.01:
                    _LOGGER.debug("User operation lock wait for %s: %.3fs", self._mac, waited)
                yield
        finally:
            async with self._user_waiting_lock:
                self._user_waiting = max(0, self._user_waiting - 1)
                queue_left = self._user_waiting
                _LOGGER.debug("User operation done for %s (queue=%s)", self._mac, queue_left)

    @property
    def is_active(self) -> bool:
        return self._status in {"01", "02", "04", "05"}

    async def setNameAndType(self):
        await self._conn.resolveIdentity()
        self._type = self._conn._type
        self._available = self._conn._available
        self._push_state_update()

    async def disconnect(self):
        await self._conn.disconnect()

    def initCallbacks(self):
        self._conn.setConnectAfter(self.sendAuth)
        self._register_callback_with_ack(Ready4SkyCommand.AUTH, self.responseAuth)
        self._register_callback_with_ack(Ready4SkyCommand.VERSION, self.responseGetVersion)
        self._register_callback_with_ack(Ready4SkyCommand.RUN_CURRENT_MODE, self._responseAck)
        self._register_callback_with_ack(Ready4SkyCommand.STOP_CURRENT_MODE, self._responseAck)
        self._register_callback_with_ack(Ready4SkyCommand.SET_STATUS_MODE, self._responseAck)
        self._register_callback_with_ack(Ready4SkyCommand.GET_STATUS_MODE, self.responseStatus)
        self._register_callback_with_ack(Ready4SkyCommand.GET_STATISTICS_WATT, self.responseStat)
        self._register_callback_with_ack(Ready4SkyCommand.GET_STARTS_COUNT, self.responseStat)
        for command in (
            Ready4SkyCommand.SET_TEMPERATURE,
            Ready4SkyCommand.SET_TIME_COOKER,
            Ready4SkyCommand.SET_IONIZATION,
            Ready4SkyCommand.SET_COLOR,
            Ready4SkyCommand.SET_BACKLIGHT_MODE,
            Ready4SkyCommand.SET_SOUND,
            Ready4SkyCommand.SET_LOCK_BUTTONS,
            Ready4SkyCommand.SET_TIME,
            Ready4SkyCommand.APPLY_FAN_SPEED
        ):
            self._register_callback_with_ack(command, self._responseAck)

    def _register_callback_with_ack(self, cmd: Ready4SkyCommand, handler: Callable[[list[str]], None]) -> None:
        cmd_key = str(cmd)

        def _wrapped(arr_hex: list[str]):
            minimum_lengths = {
                Ready4SkyCommand.AUTH: 5,
                Ready4SkyCommand.VERSION: 6,
                Ready4SkyCommand.RUN_CURRENT_MODE: 5,
                Ready4SkyCommand.STOP_CURRENT_MODE: 5,
                Ready4SkyCommand.SET_STATUS_MODE: 5,
                Ready4SkyCommand.SET_TEMPERATURE: 5,
                Ready4SkyCommand.SET_TIME_COOKER: 5,
                Ready4SkyCommand.SET_IONIZATION: 5,
                Ready4SkyCommand.SET_COLOR: 5,
                Ready4SkyCommand.SET_BACKLIGHT_MODE: 5,
                Ready4SkyCommand.SET_SOUND: 5,
                Ready4SkyCommand.SET_LOCK_BUTTONS: 5,
                Ready4SkyCommand.SET_TIME: 5,
                Ready4SkyCommand.APPLY_FAN_SPEED: 5,
                Ready4SkyCommand.GET_STATISTICS_WATT: 13,
                Ready4SkyCommand.GET_STARTS_COUNT: 9
            }
            if cmd == Ready4SkyCommand.GET_STATUS_MODE:
                minimum_length = {0: 15, 1: 13, 2: 13, 3: 16, 4: 13, 5: 13}.get(self._type)
            else:
                minimum_length = minimum_lengths.get(cmd)
            if minimum_length is None or len(arr_hex) < minimum_length:
                self._incomplete_response_total += 1
                _LOGGER.warning(
                    "Incomplete response for %s from %s: %s",
                    cmd_key,
                    self._mac,
                    arr_hex
                )
                return
            resp_iter = str(arr_hex[1]).lower()
            if cmd == Ready4SkyCommand.AUTH:
                event = self.protocol.events.get((cmd_key, resp_iter))
                if event is None or event.is_set():
                    _LOGGER.debug("Ignoring unmatched authorization response from %s", self._mac)
                    return
            handler(arr_hex)
            self._mark_response(
                cmd_key=cmd_key,
                iter_key=resp_iter,
                arr_hex=arr_hex
            )

        self._conn.setCallback(cmd, _wrapped)

    def _end_session(self, epoch: int, *, unexpected: bool = False) -> None:
        """
        Wake pending exchanges before the next session can deliver notifications
        """
        self.state_model.end_session(epoch)
        self.protocol.end()
        if unexpected:
            self._available = False
            self._push_state_update()

    def _response_wait_key(self, cmd_key: str, iter_key: str) -> tuple[str, str]:
        return cmd_key, iter_key.lower()

    def _mark_response(self, cmd_key: str, iter_key: str, arr_hex: list[str]) -> None:
        key = self._response_wait_key(cmd_key, iter_key)
        event = self.protocol.events.get(key)
        if event is not None and not event.is_set():
            _LOGGER.debug(
                "Response matched request_operation_id=%s mac=%s session_id=%s:%s command=%s iterator=%s",
                self.protocol.operations.get(key, "none"),
                self._mac,
                self._mac,
                self._conn._connection_epoch,
                cmd_key,
                iter_key
            )
            self.protocol.payloads[key] = arr_hex
            event.set()

    async def _wait_response(self, cmd_key: str, iter_key: str, timeout: float) -> list[str] | None:
        key = self._response_wait_key(cmd_key, iter_key)
        event = self.protocol.events.setdefault(key, asyncio.Event())
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
            return self.protocol.payloads.get(key)
        except asyncio.TimeoutError:
            self._response_timeout_total += 1
            return None

    async def _send_request_and_wait(
        self,
        conn,
        cmd: Ready4SkyCommand,
        data: str = "",
        timeout: float = 1.0,
        *,
        require_response: bool = False,
        require_success: bool = False,
        expected_state: dict[str, object] | None = None
    ) -> bool:
        async with self.protocol.lock:
            return await self._exchange(
                conn=conn,
                cmd=cmd,
                data=data,
                timeout=timeout,
                require_response=require_response,
                require_success=require_success,
                expected_state=expected_state
            )

    async def _exchange(
        self,
        *,
        conn,
        cmd: Ready4SkyCommand,
        data: str,
        timeout: float,
        require_response: bool,
        require_success: bool,
        expected_state: dict[str, object] | None
    ) -> bool:
        """
        Register a waiter before writing and correlate one application response
        """
        if expected_state is not None and (
            cmd != Ready4SkyCommand.GET_STATUS_MODE or not expected_state
        ):
            raise ValueError("State verification requires a status request and expected fields")
        cmd_key = str(cmd)
        req_iter = conn.getHexNextIter()
        wait_key = self._response_wait_key(cmd_key, req_iter)
        self.protocol.events[wait_key] = asyncio.Event()
        operation_id = OPERATION_ID.get() or next_operation_id()
        token = OPERATION_ID.set(operation_id)
        session_id = f"{self._mac}:{conn._connection_epoch}"
        self.protocol.operations[wait_key] = operation_id
        started_at = time.monotonic()
        request_epoch = conn._connection_epoch
        outcome = "error"
        _LOGGER.debug(
            "Request started request_operation_id=%s mac=%s session_id=%s:%s command=%s iterator=%s",
            operation_id,
            self._mac,
            self._mac,
            conn._connection_epoch,
            cmd_key,
            req_iter
        )
        try:
            ok = await conn.makeRequest('55' + req_iter + cmd_key + data + 'aa')
            response = self.protocol.payloads.get(wait_key)
            if ok and response is None:
                response = await self._wait_response(
                    cmd_key=cmd_key,
                    iter_key=req_iter,
                    timeout=timeout
                )
            if conn._connection_epoch != request_epoch:
                outcome = "session_ended"
                raise CommandOutcomeUnknown(cmd_key)
            if response is None:
                outcome = "write_failed" if not ok else "response_missing"
                self._response_missing_total += 1
                _LOGGER.debug("No response for %s iter=%s on %s", cmd_key, req_iter, self._mac)
                if require_response or require_success:
                    raise CommandOutcomeUnknown(cmd_key)
                return False
            self._response_count += 1
            self._response_latencies_ms.append(
                (time.monotonic() - started_at) * 1000
            )
            self._last_response_command = cmd_key
            if require_success and not self._is_success_ack(response):
                outcome = "rejected"
                raise CommandRejected(cmd_key)
            outcome = "response_received"
            if expected_state is not None:
                snapshot = parse_status(
                    device_type=self._type,
                    frame=response
                )
                matches = all(
                    key in snapshot and snapshot[key] == value
                    for key, value in expected_state.items()
                )
                outcome = "state_matched" if matches else "state_mismatched"
                return matches
            return True
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        finally:
            _LOGGER.debug(
                "Request finished request_operation_id=%s mac=%s session_id=%s command=%s iterator=%s outcome=%s elapsed_s=%.3f",
                operation_id,
                self._mac,
                session_id,
                cmd_key,
                req_iter,
                outcome,
                time.monotonic() - started_at
            )
            self.protocol.events.pop(wait_key, None)
            self.protocol.payloads.pop(wait_key, None)
            self.protocol.operations.pop(wait_key, None)
            OPERATION_ID.reset(token)

    @staticmethod
    def _is_success_ack(arr_hex: list[str] | None) -> bool:
        return bool(arr_hex and len(arr_hex) > 3 and arr_hex[3] == "01")

    def hexToRgb(self, hexa: str):
        return tuple(int(hexa[i:i + 2], 16) for i in (0, 2, 4))

    def rgbToHex(self, rgb):
        return '%02x%02x%02x' % rgb

    @staticmethod
    def hexToDec(hexChr: str) -> int:
        return BLEReady4SkyClient.hexToDec(hexChr)

    @staticmethod
    def decToHex(num: int) -> str:
        return BLEReady4SkyClient.decToHex(num)

    async def sendAuth(self, conn):
        self._type = conn._type

        self._auth = False
        if not await self._send_request_and_wait(
            conn=conn,
            cmd=Ready4SkyCommand.AUTH,
            data=self._key,
            timeout=3.0
        ):
            raise Exception('error auth timeout')

        if self._auth is False:
            raise Exception('error auth')

        return True

    def responseAuth(self, arrayHex):
        if self._type in [0, 1, 3, 4, 5] and arrayHex[3] == '01':
            self._auth = True
        elif self._type == 2 and arrayHex[3] == '02':
            self._auth = True
        else:
            self._auth = False

        return self._auth

    async def sendGetVersion(self, conn):
        return await self._send_request_and_wait(conn, Ready4SkyCommand.VERSION, timeout=1.0)

    def responseGetVersion(self, arrHex):
        observation = parse_version(arrHex)
        self._record_observation(observation)
        self._firmware_ver = observation["firmware_version"]
        self._push_state_update()

    async def sendOn(self, conn):
        if self._type == 0:
            return ProtocolStepOutcome.NOT_REQUIRED

        if self._type in [1, 2, 3, 4, 5]:
            await self._send_request_and_wait(
                conn=conn,
                cmd=Ready4SkyCommand.RUN_CURRENT_MODE,
                timeout=1.0,
                require_success=True
            )
            return ProtocolStepOutcome.EXECUTED

        raise UnsupportedCommandError(
            f"Command 03 is unsupported for device type {self._type}"
        )

    async def sendOff(self, conn):
        return await self._send_request_and_wait(conn, Ready4SkyCommand.STOP_CURRENT_MODE, timeout=1.0, require_success=True)

    @property
    def capabilities(self) -> DeviceCapabilities:
        """
        Resolve capabilities from the current identity without a stale cache
        """
        return DEVICE_CAPABILITIES.get(self._type, UNKNOWN_CAPABILITIES)

    @property
    def supports_clock_sync(self) -> bool:
        """
        Match clock support to the command sets implemented by this integration
        """
        return self.capabilities.clock

    def require_clock_sync(self) -> None:
        """
        Invalidate the clock after HA detects the appliance returning
        """
        self._clock_sync_required = True

    async def sendSyncDateTime(self, conn):
        if self.capabilities.known and not self.supports_clock_sync:
            return ProtocolStepOutcome.NOT_REQUIRED

        if self.supports_clock_sync:
            now = int(time.time()).to_bytes(4, byteorder="little").hex()
            zone = ZoneInfo(self.hass.config.time_zone)
            offset_seconds = int(datetime.now(zone).utcoffset().total_seconds())
            offset = offset_seconds.to_bytes(
                length=4,
                byteorder="little",
                signed=True
            ).hex()

            await self._send_request_and_wait(
                conn=conn,
                cmd=Ready4SkyCommand.SET_TIME,
                data=now + offset,
                timeout=1.0
            )
            self._clock_sync_required = False
            self._background_read_times["clock"] = time.monotonic()
            return ProtocolStepOutcome.EXECUTED

        raise UnsupportedCommandError(
            f"Command 6e is unsupported for device type {self._type}"
        )

    def background_reads_due(self) -> tuple[str, ...]:
        """
        List independent maintenance reads without consuming the status budget
        """
        if not self._available:
            return ()
        now = time.monotonic()
        intervals = {
            "energy": 30.0 if self.is_active else 120.0,
            "starts": 30.0 if self.is_active else 120.0
        }
        if self.supports_clock_sync:
            intervals["clock"] = 600.0
        due = tuple(
            key for key, interval in intervals.items()
            if now - self._background_read_times.get(key, 0.0) >= interval
        )

        if self.supports_clock_sync and self._clock_sync_required:
            return ("clock", *(key for key in due if key != "clock"))
        return due

    async def background_read(self, kind: str) -> bool | None:
        """
        Perform one bounded maintenance exchange and then yield the scheduler
        """
        commands = {
            "energy": Ready4SkyCommand.GET_STATISTICS_WATT,
            "starts": Ready4SkyCommand.GET_STARTS_COUNT
        }
        if kind not in (*commands, "clock"):
            raise ValueError(f"Unknown background read: {kind}")
        try:
            async with self._op_lock:
                conn = await self._conn.acquire_session(blocking=False)
                try:
                    if kind == "clock":
                        completed = await self.sendSyncDateTime(conn)
                    else:
                        completed = await self._send_request_and_wait(
                            conn=conn,
                            cmd=commands[kind],
                            data="00",
                            timeout=1.0
                        )
                    if completed:
                        self._background_read_times[kind] = time.monotonic()
                        self._push_state_update()
                    return bool(completed)
                finally:
                    await self._conn.release_session()
        except BusyConnectionError:
            return None

    def responseStat(self, arrHex):
        observation = parse_statistics(arrHex)
        self._record_observation(observation)
        if "energy_wh" in observation:
            self._Watts = observation["energy_wh"]
        if "times_started" in observation:
            self._times = observation["times_started"]
        self._push_state_update()

    async def sendStatus(self, conn):
        if await self._send_request_and_wait(conn, Ready4SkyCommand.GET_STATUS_MODE, timeout=1.0):
            return True

        return False

    async def _read_control_status(
        self,
        conn,
        *,
        expected: dict[str, object]
    ) -> bool:
        """
        Confirm expected fields through correlated status responses
        """
        session = self._conn._connection_epoch
        try:
            for attempt in range(2):
                matched = await self._send_request_and_wait(
                    conn=conn,
                    cmd=Ready4SkyCommand.GET_STATUS_MODE,
                    expected_state=expected
                )
                if self._conn._connection_epoch != session:
                    break
                if matched:
                    return True
                if attempt == 0:
                    await asyncio.sleep(0.8)
        except (BleakError, OSError) as error:
            raise CommandOutcomeUnknown("06") from error
        raise CommandOutcomeUnknown("06")

    def responseStatus(self, arrHex):
        observation = parse_status(device_type=self._type, frame=arrHex)
        self._record_observation(observation)
        self._status = observation["status"]
        self._mode = observation["mode"]
        if self.capabilities.kettle:
            self._temp = observation["current_temperature"]
            self._tgtemp = observation.get("target_temperature", self._tgtemp)
            if "boiling_adjustment" in observation:
                self._boiltime = self.decToHex(observation["boiling_adjustment"] + 128)
            self._conf_sound_on = observation.get("conf_sound_on", self._conf_sound_on)
        elif self._type == 3:
            self._ion = observation["ionization"]
        elif self._type == 5:
            self._prog = observation["program"]
            self._sprog = observation["subprogram"]
            self._temp = observation["reported_temperature"]
            if self._temp:
                self._tgtemp = self._temp
            self._ph = observation["program_hours"]
            self._pm = observation["program_minutes"]
            self._th = observation["timer_hours"]
            self._tm = observation["timer_minutes"]

        self._time_upd = time.strftime("%H:%M")
        now = time.monotonic()
        if self._last_status_ts:
            self._status_intervals.append(now - self._last_status_ts)
        self._last_status_ts = now
        # Reflect real device mode immediately in disconnect policy.
        self._conn.set_disconnect_delay(self._recommended_disconnect_delay())
        self._push_state_update()

    def _record_observation(self, values: dict) -> None:
        """
        Store packet fields as observations from the current BLE session
        """
        self.state_model.observe(
            values=values,
            source=ObservationSource.DEVICE,
            received_at=time.monotonic(),
            session=self._conn._connection_epoch
        )

    async def sendConfEnableSound(self, conn, on: bool):
        if not self.capabilities.kettle_settings:
            raise UnsupportedCommandError(
                f"Command 3c is unsupported for device type {self._type}"
            )

        await self._send_request_and_wait(
            conn=conn,
            cmd=Ready4SkyCommand.SET_SOUND,
            data=self.decToHex(int(on)),
            timeout=1.0,
            require_response=True
        )
        return ProtocolStepOutcome.EXECUTED

    async def setConfEnableSound(self, on: bool):
        async with self._user_operation():
            try:
                async with self._conn as conn:
                    if await self.sendConfEnableSound(conn, on):
                        return await self._read_control_status(
                            conn=conn,
                            expected={"conf_sound_on": bool(on)}
                        )
            except (CommandError, UnsupportedCommandError):
                raise
            except Exception as ex:
                _LOGGER.debug("setConfEnableSound failed for %s: %s", self._mac, ex)

        return False

    async def set_button_lock(self, *, enabled: bool):
        """
        Set the physical button lock and verify its reported state
        """
        if not self.capabilities.kettle_settings:
            raise UnsupportedCommandError("Button lock is unsupported")
        async with self._user_operation():
            async with self._conn as conn:
                await self._send_request_and_wait(
                    conn=conn,
                    cmd=Ready4SkyCommand.SET_LOCK_BUTTONS,
                    data=self.decToHex(int(enabled)),
                    timeout=1.5,
                    require_response=True,
                    require_success=True
                )
                await self._read_control_status(
                    conn=conn,
                    expected={"button_lock": enabled}
                )

    async def set_boiling_adjustment(self, *, adjustment: int):
        """
        Preserve the current program while changing its boiling correction
        """
        adjustment = int(adjustment)
        if not self.capabilities.kettle_settings or not -5 <= adjustment <= 5:
            raise UnsupportedCommandError("Unsupported boiling correction")
        async with self._user_operation():
            async with self._conn as conn:
                # Refresh mode/target bytes for the payload with a plain status
                # read; an empty expected mapping is rejected by the exchange.
                await self._send_request_and_wait(
                    conn=conn,
                    cmd=Ready4SkyCommand.GET_STATUS_MODE,
                    timeout=1.0,
                    require_response=True
                )
                if self.state_model.observed("boiling_adjustment") is None:
                    raise UnsupportedCommandError(
                        "Устройство не поддерживает изменение длительности кипения"
                    )
                payload = self._mode + "00" + self.decToHex(self._tgtemp)
                payload += "00000000000000000000" + self.decToHex(adjustment + 128) + "0000"
                await self._send_request_and_wait(
                    conn=conn,
                    cmd=Ready4SkyCommand.SET_STATUS_MODE,
                    data=payload,
                    timeout=1.5,
                    require_response=True,
                    require_success=True
                )
                try:
                    await self._read_control_status(
                        conn=conn,
                        expected={"boiling_adjustment": adjustment}
                    )
                except CommandOutcomeUnknown as error:
                    raise CommandOutcomeUnknown("boiling_adjustment") from error

    async def setUseBacklight(self, on: bool):
        async with self._user_operation():
            try:
                async with self._conn as conn:
                    if await self.sendUseBackLight(
                        conn=conn,
                        on=on
                    ):
                        self.remember_backlight_setting(enabled=on)
                        return ProtocolOperationResult.acknowledged(
                            reason="write_only_setting"
                        )
            except (CommandError, UnsupportedCommandError):
                raise
            except Exception as ex:
                _LOGGER.debug("setUseBacklight failed for %s: %s", self._mac, ex)

        return False

    # 00 - boil
    # 01 - heat
    # 03 - backlight (boil by default)
    # temp - temp or rgb in HEX
    async def sendMode(self, conn, mode: str, temp: str = '00'):
        if self._type == 4:
            return ProtocolStepOutcome.NOT_REQUIRED

        if self._type == 0:
            str2b = mode + '00' + temp + '00'
        elif self.capabilities.kettle_settings:
            str2b = mode + '00' + temp + '00000000000000000000' + self._boiltime + '0000'
        else:
            raise UnsupportedCommandError(
                f"Command 05 kettle payload is unsupported for device type {self._type}"
            )

        await self._send_request_and_wait(
            conn=conn,
            cmd=Ready4SkyCommand.SET_STATUS_MODE,
            data=str2b,
            timeout=1.0,
            require_success=mode != MODE_LIGHT,
            require_response=True
        )
        if mode == MODE_LIGHT:
            await self._read_control_status(
                conn=conn,
                expected={"mode": MODE_LIGHT}
            )
        return ProtocolStepOutcome.EXECUTED

    async def sendModeCook(self, conn, prog, sprog, temp, hours, minutes, dhours, dminutes, heat):
        if self._type == 5:
            str2b = prog + sprog + temp + hours + minutes + dhours + dminutes + heat
            await self._send_request_and_wait(
                conn=conn,
                cmd=Ready4SkyCommand.SET_STATUS_MODE,
                data=str2b,
                timeout=1.0,
                require_success=True
            )
            return ProtocolStepOutcome.EXECUTED

        raise UnsupportedCommandError(
            f"Command 05 cooker payload is unsupported for device type {self._type}"
        )

    @staticmethod
    def _responseAck(_arr_hex: list[str]) -> None:
        """
        Complete command and iterator waiters for control responses
        """

    async def sendTimerCook(self, conn, hours, minutes):
        if self._type == 5:
            await self._send_request_and_wait(
                conn=conn,
                cmd=Ready4SkyCommand.SET_TIME_COOKER,
                data=hours + minutes,
                timeout=1.0,
                require_response=True
            )
            return ProtocolStepOutcome.EXECUTED

        raise UnsupportedCommandError(
            f"Command 0c is unsupported for device type {self._type}"
        )

    async def sendTemperature(self, conn, temp: str):
        """
        Send a temperature byte or fan speed from 00 through 06
        """
        if self._type in [1, 2, 3, 5]:
            await self._send_request_and_wait(
                conn=conn,
                cmd=Ready4SkyCommand.SET_TEMPERATURE,
                data=temp,
                timeout=1.0,
                require_response=True
            )
            return ProtocolStepOutcome.EXECUTED

        if self._type == 0:
            return ProtocolStepOutcome.NOT_REQUIRED

        raise UnsupportedCommandError(
            f"Command 0b is unsupported for device type {self._type}"
        )

    async def sendIonCmd(self, conn, onoff):
        """
        Set ionization to 00 for off or 01 for on
        """
        if self._type == 3:
            await self._send_request_and_wait(
                conn=conn,
                cmd=Ready4SkyCommand.SET_IONIZATION,
                data=onoff,
                timeout=1.0,
                require_response=True
            )
            return ProtocolStepOutcome.EXECUTED

        raise UnsupportedCommandError(
            f"Command 1b is unsupported for device type {self._type}"
        )

    async def sendAfterSpeed(self, conn):
        if self._type == 3:
            await self._send_request_and_wait(
                conn=conn,
                cmd=Ready4SkyCommand.APPLY_FAN_SPEED,
                data="00",
                timeout=1.0,
                require_response=True
            )
            return ProtocolStepOutcome.EXECUTED

        raise UnsupportedCommandError(
            f"Command 09 is unsupported for device type {self._type}"
        )

    async def sendUseBackLight(self, conn, on: bool | None = None):
        onoff = "00"
        if self.capabilities.kettle_settings:
            requested = self._use_backlight if on is None else on
            if requested:
                onoff = "01"

            await self._send_request_and_wait(
                conn=conn,
                cmd=Ready4SkyCommand.SET_BACKLIGHT_MODE,
                data='c8c8' + onoff,
                timeout=1.0,
                require_response=True
            )
            return ProtocolStepOutcome.EXECUTED

        raise UnsupportedCommandError(
            f"Command 37 is unsupported for device type {self._type}"
        )

    async def sendSetLights(
        self,
        conn,
        boilOrLight='01',
        rgb1='0000ff',
        brightness: int | None = None,
        rgb2: tuple[int, int, int] | None = None
    ):
        """
        Set 00 boil illumination or 01 nightlight colors
        """
        if self.capabilities.kettle_settings:
            scale_light = ['28', '46', '64'] if boilOrLight == "00" else ['00', '32', '64']
            bright = self.decToHex(
                self._nightlight_brightness if brightness is None else brightness
            )
            final_rgb = self.rgbToHex(self._rgb2 if rgb2 is None else rgb2)

            await self._send_request_and_wait(
                conn=conn,
                cmd=Ready4SkyCommand.SET_COLOR,
                data=boilOrLight
                + scale_light[0] + bright + rgb1
                + scale_light[1] + bright + rgb1
                + scale_light[2] + bright + final_rgb,
                timeout=1.0,
                require_response=True
            )
            return ProtocolStepOutcome.EXECUTED

        raise UnsupportedCommandError(
            f"Command 32 is unsupported for device type {self._type}"
        )

    async def startNightColor(
        self,
        *,
        rgb1: tuple[int, int, int] | None = None,
        brightness: int | None = None
    ):
        requested_rgb = self._rgb1 if rgb1 is None else rgb1
        requested_brightness = self._nightlight_brightness if brightness is None else brightness
        async with self._user_operation():
            try:
                async with self._conn as conn:
                    if self._status == STATUS_ON and self._mode != MODE_LIGHT:
                        if not await self.sendOff(conn):
                            return False

                    if await self.sendSetLights(
                        conn=conn,
                        boilOrLight='01',
                        rgb1=self.rgbToHex(requested_rgb),
                        brightness=requested_brightness
                    ):
                        if await self.sendMode(conn, MODE_LIGHT):
                            if await self.sendOn(conn):
                                if await self._read_control_status(
                                    conn=conn,
                                    expected={"status": STATUS_ON, "mode": MODE_LIGHT}
                                ):
                                    self._rgb1 = requested_rgb
                                    self._nightlight_brightness = requested_brightness
                                    self._push_state_update()
                                    return ProtocolOperationResult.acknowledged(
                                        reason="partial_state_confirmation"
                                    )
            except (CommandError, UnsupportedCommandError):
                raise
            except Exception as ex:
                _LOGGER.debug("startNightColor failed for %s: %s", self._mac, ex)

        return False

    async def modeOn(self, mode=MODE_BOIL, temp: int = 0):
        async with self._user_operation():
            try:
                async with self._conn as conn:
                    if self._status != STATUS_OFF:
                        if not await self.sendOff(conn):
                            return False

                    if await self.sendMode(
                        conn=conn,
                        mode=mode,
                        temp=self.decToHex(temp)
                    ):
                        if await self.sendOn(conn):
                            expected = {"status": STATUS_ON, "mode": mode}
                            if mode in (MODE_KEEP_WARM, MODE_BOIL_AND_WARM):
                                expected["target_temperature"] = temp
                            return await self._read_control_status(
                                conn=conn,
                                expected=expected
                            )
            except (CommandError, UnsupportedCommandError):
                raise
            except Exception as ex:
                _LOGGER.debug("modeOn failed for %s: %s", self._mac, ex)

        return False

    async def modeOnCook(self, prog, sprog, temp, hours, minutes, dhours='00', dminutes='00', heat='01'):
        async with self._user_operation():
            try:
                async with self._conn as conn:
                    if self._status != STATUS_OFF:
                        if not await self.sendOff(conn):
                            return False

                    if await self.sendModeCook(
                        conn=conn,
                        prog=prog,
                        sprog=sprog,
                        temp=temp,
                        hours=hours,
                        minutes=minutes,
                        dhours=dhours,
                        dminutes=dminutes,
                        heat=heat
                    ):
                        if await self.sendOn(conn):
                            if await self._read_control_status(
                                conn=conn,
                                expected={
                                    "status": STATUS_ON,
                                    "program": prog,
                                    "subprogram": sprog
                                }
                            ):
                                return ProtocolOperationResult.acknowledged(
                                    reason="partial_state_confirmation"
                                )
            except (CommandError, UnsupportedCommandError):
                raise
            except Exception as ex:
                _LOGGER.debug("modeOnCook failed for %s: %s", self._mac, ex)

        return False

    async def modeTempCook(self, temp):
        async with self._user_operation():
            try:
                async with self._conn as conn:
                    if await self.sendTemperature(conn, temp):
                        self.remember_target_temperature(
                            temperature=self.hexToDec(temp)
                        )
                        return ProtocolOperationResult.acknowledged(
                            reason="temperature_semantics_unverified"
                        )
            except (CommandError, UnsupportedCommandError):
                raise
            except Exception as ex:
                _LOGGER.debug("modeTempCook failed for %s: %s", self._mac, ex)

        return False

    async def modeFan(self, speed):
        async with self._user_operation():
            try:
                async with self._conn as conn:
                    if await self.sendTemperature(conn, speed):
                        if await self.sendAfterSpeed(conn):
                            if self._status == STATUS_OFF:
                                if not await self.sendOn(conn):
                                    return False
                            return await self._read_control_status(
                                conn=conn,
                                expected={"status": STATUS_ON, "mode": speed}
                            )
            except (CommandError, UnsupportedCommandError):
                raise
            except Exception as ex:
                _LOGGER.debug("modeFan failed for %s: %s", self._mac, ex)

        return False

    async def modeIon(self, onoff):
        async with self._user_operation():
            try:
                async with self._conn as conn:
                    if await self.sendIonCmd(conn, onoff):
                        return await self._read_control_status(
                            conn=conn,
                            expected={"ionization": onoff}
                        )
            except (CommandError, UnsupportedCommandError):
                raise
            except Exception as ex:
                _LOGGER.debug("modeIon failed for %s: %s", self._mac, ex)

        return False

    async def modeTimeCook(self, hours, minutes):
        async with self._user_operation():
            try:
                async with self._conn as conn:
                    if await self.sendTimerCook(
                        conn=conn,
                        hours=hours,
                        minutes=minutes
                    ):
                        return await self._read_control_status(
                            conn=conn,
                            expected={
                                "program_hours": self.hexToDec(hours),
                                "program_minutes": self.hexToDec(minutes)
                            }
                        )
            except (CommandError, UnsupportedCommandError):
                raise
            except Exception as ex:
                _LOGGER.debug("modeTimeCook failed for %s: %s", self._mac, ex)

        return False

    async def modeOff(self):
        async with self._user_operation():
            try:
                async with self._conn as conn:
                    if await self.sendOff(conn):
                        return await self._read_control_status(
                            conn=conn,
                            expected={"status": STATUS_OFF}
                        )
            except (CommandError, UnsupportedCommandError):
                raise
            except Exception as ex:
                _LOGGER.debug("modeOff failed for %s: %s", self._mac, ex)

        return False

    async def setTemperatureHeat(self, temp: int = CONF_MIN_TEMP):
        temp = CONF_MIN_TEMP if temp < CONF_MIN_TEMP else temp
        temp = CONF_MAX_TEMP if temp > CONF_MAX_TEMP else temp

        if self._type == 0:
            self.remember_target_temperature(temperature=temp)
            return ProtocolOperationResult.acknowledged(
                reason="local_setting_only"
            )

        async with self._user_operation():
            try:
                async with self._conn as conn:
                    if await self.sendTemperature(conn, self.decToHex(temp)):
                        self.remember_target_temperature(temperature=temp)
                        return ProtocolOperationResult.acknowledged(
                            reason="application_ack_only"
                        )
            except (CommandError, UnsupportedCommandError):
                raise
            except Exception as ex:
                _LOGGER.debug("setTemperatureHeat failed for %s: %s", self._mac, ex)

        return False

    async def update(self, now, **kwargs) -> bool | None:
        force_connect = bool(kwargs.get("force_connect", False))
        update_source = str(kwargs.get("source", "poll"))
        if self._op_lock.locked() or await self._has_user_waiting():
            _LOGGER.debug("Poll skipped for %s: user operation in progress", self._mac)
            self._poll_skip_total += 1
            self._poll_outcome = "busy_operation"
            return None

        if not self._available:
            self.require_clock_sync()

        visible_now = self._conn._get_ble_device() is not None
        if not visible_now:
            self._offline_streak += 1
            if self._offline_streak >= 3:
                self._cold_mode = True
                if self._available:
                    self._available = False
                    self._push_state_update()
                _LOGGER.debug(
                    "Poll cold-mode skip for %s: offline streak=%s (status=%s)",
                    self._mac,
                    self._offline_streak,
                    self._status,
                )
                self._poll_skip_total += 1
                self._poll_outcome = "not_visible"
                return None
        else:
            self._offline_streak = 0
            self._cold_mode = False

        if (
            not force_connect
            and time.monotonic() - self._last_status_ts < 1.5
        ):
            _LOGGER.debug("Poll skipped for %s: recent push-notification update", self._mac)
            self._poll_skip_total += 1
            self._poll_outcome = "recent_notification"
            return None

        session_acquired = False
        poll_started = time.monotonic()
        self._poll_outcome = "failed"
        try:
            # Poll must not block user commands on connect phase.
            conn = await self._conn.acquire_session(blocking=force_connect is True)
            session_acquired = True
            async with self._op_lock:
                # Keep active devices connected; idle ones may disconnect by delay timer.
                self._conn.set_disconnect_delay(self._recommended_disconnect_delay())
                status_ok = await self.sendStatus(conn)
                if status_ok:
                    self._update_counter += 1
                    self._available = True
                    self._conn.set_disconnect_delay(self._recommended_disconnect_delay())
                    _LOGGER.debug(
                        "Poll success for %s in %.3fs (active=%s, counter=%s, source=%s, force=%s)",
                        self._mac,
                        time.monotonic() - poll_started,
                        self.is_active,
                        self._update_counter,
                        update_source,
                        force_connect,
                    )
                    self._poll_outcome = "status_received"
                    return True
        except BusyConnectionError:
            # Another device is in connect/transaction phase; skip this poll cycle.
            _LOGGER.debug(
                "Poll skipped for %s: BLE connect slot busy/backoff (source=%s, force=%s)",
                self._mac,
                update_source,
                force_connect,
            )
            self._poll_skip_total += 1
            self._poll_outcome = "radio_busy_or_backoff"
            return None
        except BleakError as ex:
            self._available = False
            self._push_state_update()
            _LOGGER.debug("Poll BLE error for %s: %s", self._mac, ex)
            return False
        except Exception:
            self._available = False
            self._push_state_update()
            _LOGGER.exception("Poll failed for %s", self._mac)
        finally:
            if session_acquired:
                await self._conn.release_session()

        return False

    async def firstConnect(self):
        _LOGGER.debug('FIRST CONNECT')

        initialized = False
        async with self._op_lock:
            async with self._conn as conn:
                if await self.sendGetVersion(conn):
                    status_ok = await self.sendSyncDateTime(conn) and await self.sendStatus(conn)
                    if status_ok:
                        self._update_counter += 1
                        self._available = True
                        self._background_read_times.clear()
                        self._push_state_update()
                        initialized = True

        if initialized:
            # Release radio immediately after startup init so next device can init
            # without forced peer disconnect/handoff races.
            await self._conn.disconnect()
            # BlueZ/AcquireNotify teardown is slightly asynchronous; a short settle delay
            # avoids immediate reconnect races on the next device startup init.
            await asyncio.sleep(0.2)
            return True

        self._available = False
        self._push_state_update()

        return False
