#!/usr/local/bin/python3
# coding: utf-8

import asyncio
import binascii
import logging
import time
from collections import deque
from contextlib import asynccontextmanager

from .radio import BusyConnectionError, get_radio
from textwrap import wrap

from bleak import (BleakClient, BleakError)
from bleak_retry_connector import BleakOutOfConnectionSlotsError, establish_connection
from homeassistant.components import bluetooth

from .r4sconst import SUPPORTED_DEVICES
from .tracing import OPERATION_ID

_LOGGER = logging.getLogger(__name__)

UART_RX_CHAR_UUID = "6E400002-B5A3-F393-E0A9-E50E24DCCA9E"
UART_TX_CHAR_UUID = "6E400003-B5A3-F393-E0A9-E50E24DCCA9E"

class BLEReady4SkyClient:
    def __init__(self, hass, mac, key, name=None):
        self._name = (name or "").strip()
        self._type = SUPPORTED_DEVICES.get(self._name)
        self._hass = hass
        self._mac = mac.upper()
        self._key = key
        self._iter = 0
        self._callbacks = {}
        self._afterConnectCallback = None
        self._conn = None
        self._device = None
        self._available = False
        self._connect_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._session_lock = asyncio.Lock()
        self._notifications_enabled = False
        self._notification_count = 0
        self._invalid_notification_count = 0
        self._notification_history = deque(maxlen=16)
        self._session_users = 0
        self._gate_held = False
        self._pairing_active = False
        self._holds_global_radio = False
        self._radio_waiters = 0
        self._disconnect_done = asyncio.Event()
        self._disconnect_done.set()
        self._disconnect_task: asyncio.Task | None = None
        self._disconnect_delay = 300
        self._backoff_seconds = 0
        self._max_backoff_seconds = 20
        self._next_connect_ts = 0.0
        self._connection_epoch = 0
        self._session_started_callback = None
        self._session_ended_callback = None
        self._last_activity = time.monotonic()
        self._connect_fail_streak = 0
        self._connect_fail_total = 0
        self._connect_success_total = 0
        self._last_connect_ok_ts = 0.0
        self._last_connect_fail_ts = 0.0
        self._avg_connect_ms = 0.0
        self._connect_samples_ms = deque(maxlen=128)
        self._disconnect_last_ms = None
        self._disconnect_fail_total = 0
        self._radio = get_radio(hass)

    async def _session_users_count(self) -> int:
        async with self._session_lock:
            return self._session_users

    def _get_ble_device(self):
        device = bluetooth.async_ble_device_from_address(
            hass=self._hass,
            address=self._mac,
            connectable=True
        )
        if device is None:
            # Fallback to any known advertisement record for metadata
            device = bluetooth.async_ble_device_from_address(
                hass=self._hass,
                address=self._mac,
                connectable=False
            )
        return device

    async def _resolve_ble_device(self, attempts: int = 1, delay: float = 1.0):
        for i in range(attempts):
            device = self._get_ble_device()
            if device is not None:
                return device
            if i < attempts - 1:
                await asyncio.sleep(delay)
        return None

    async def resolveIdentity(self, refresh: bool = False) -> bool:
        # Use cached name as primary identity source; only query scanner when needed.
        if self._name and not refresh:
            self._type = SUPPORTED_DEVICES.get(self._name)
            if self._type is not None:
                self._available = True
                return True

        # After HA restart scanner cache can be empty for a few seconds.
        self._device = await self._resolve_ble_device(attempts=8, delay=1.0) or self._device
        if self._device is None:
            self._available = False
            _LOGGER.debug('Device "%s" not found on bluetooth network', self._mac)
            return self._type is not None

        resolved_name = (getattr(self._device, "name", None) or self._name or "").strip()
        if not resolved_name:
            self._available = False
            _LOGGER.debug('Device "%s" has no BLE name in advertisements yet', self._mac)
            return self._type is not None

        self._name = resolved_name
        self._type = SUPPORTED_DEVICES.get(self._name)
        if self._type is None:
            self._available = False
            _LOGGER.error('Device "%s" not supported. Please report developer or view file r4sconst.py', self._name)
            return False

        self._available = True
        return True

    def _seconds_until_next_attempt(self) -> int:
        return max(0, int(self._next_connect_ts - time.monotonic()))

    def _schedule_backoff(self, visible_hint: bool | None = None):
        # Adaptive backoff profile:
        # - visible device in BLE cache: retry quickly;
        # - not visible (likely powered off/out of range): retry slower.
        if visible_hint is True:
            base = 2
            max_backoff = 10
        elif visible_hint is False:
            base = 8
            max_backoff = 120
        else:
            base = 5
            max_backoff = self._max_backoff_seconds

        self._backoff_seconds = base if self._backoff_seconds == 0 else min(self._backoff_seconds * 2, max_backoff)
        self._next_connect_ts = time.monotonic() + self._backoff_seconds
        _LOGGER.debug(
            "BLE reconnect backoff for %s set to %ss",
            self._mac,
            self._backoff_seconds,
        )

    def _reset_backoff(self):
        self._backoff_seconds = 0
        self._next_connect_ts = 0.0

    def _record_connect_success(self, duration_s: float):
        self._connect_success_total += 1
        self._connect_fail_streak = 0
        self._last_connect_ok_ts = time.time()
        connect_ms = duration_s * 1000.0
        self._connect_samples_ms.append(connect_ms)
        # EMA keeps the metric stable but still responsive to regression.
        if self._avg_connect_ms <= 0:
            self._avg_connect_ms = connect_ms
        else:
            self._avg_connect_ms = (self._avg_connect_ms * 0.8) + (connect_ms * 0.2)

    def _record_connect_failure(self):
        self._connect_fail_total += 1
        self._connect_fail_streak += 1
        self._last_connect_fail_ts = time.time()

    async def __aenter__(self):
        return await self.acquire_session(blocking=True)

    @asynccontextmanager
    async def pairing_session(self):
        """
        Hold exclusive access until pairing and connection cleanup finish
        """
        gate = self._radio.gate
        if self._radio.closed:
            raise RuntimeError("Ready4Sky radio is closed")
        await gate.acquire(pairing=True, blocking=True)
        self._pairing_active = True
        try:
            yield
        finally:
            cleanup = asyncio.create_task(self.disconnect())
            try:
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    await cleanup
                    raise
            finally:
                self._pairing_active = False
                gate.release()

    async def acquire_session(self, blocking: bool = True):
        gate = self._radio.gate
        if self._radio.closed:
            raise RuntimeError("Ready4Sky radio is closed")
        regular_session = not self._pairing_active
        if regular_session:
            await gate.acquire(pairing=False, blocking=blocking)
        try:
            if self._radio.closed:
                raise RuntimeError("Ready4Sky radio is closed")
            result = await self._acquire_session(blocking=blocking)
        except BaseException:
            if regular_session:
                gate.release()
            raise
        if regular_session:
            self._gate_held = True
        return result

    async def _acquire_session(self, blocking: bool = True):
        if self._disconnect_task is not None and not self._disconnect_task.done():
            self._disconnect_task.cancel()
            self._disconnect_task = None

        started = time.monotonic()
        attempts = 1 if not blocking else 1000000
        for _ in range(attempts):
            acquired_radio = False
            adopted_radio = False
            already_holds_radio = False
            waiting_for_radio = False
            try:
                async with self._session_lock:
                    already_holds_radio = self._holds_global_radio
                    if self._session_users > 0 and self._conn is not None and self._conn.is_connected:
                        self._last_activity = time.monotonic()
                        self._session_users += 1
                        _LOGGER.debug(
                            "BLE session acquired for %s in %.3fs (blocking=%s, users=%s)",
                            self._mac,
                            time.monotonic() - started,
                            blocking,
                            self._session_users,
                        )
                        return self

                if not already_holds_radio:
                    radio_sem = self._radio.semaphore
                    self._radio_waiters += 1
                    waiting_for_radio = True
                    if blocking:
                        await radio_sem.acquire()
                        acquired_radio = True
                    else:
                        try:
                            await asyncio.wait_for(radio_sem.acquire(), timeout=0.001)
                            acquired_radio = True
                        except asyncio.TimeoutError as ex:
                            raise BusyConnectionError("Global radio slot is busy") from ex

                await self.ensure_connected(blocking=blocking)
                async with self._session_lock:
                    if self._conn is not None and self._conn.is_connected:
                        self._last_activity = time.monotonic()
                        self._session_users += 1
                        if acquired_radio:
                            # This session now owns global radio until users drop to 0.
                            self._holds_global_radio = True
                            adopted_radio = True
                        _LOGGER.debug(
                            "BLE session acquired for %s in %.3fs (blocking=%s, users=%s)",
                            self._mac,
                            time.monotonic() - started,
                            blocking,
                            self._session_users,
                        )
                        return self
            except BusyConnectionError:
                raise
            except Exception:
                raise
            finally:
                if waiting_for_radio:
                    self._radio_waiters = max(0, self._radio_waiters - 1)
                if acquired_radio and not adopted_radio:
                    self._radio.semaphore.release()
            if not blocking:
                break
            # Avoid tight spin loop when connection is unstable.
            await asyncio.sleep(0.05)

        raise BleakError(f"Unable to acquire BLE session for {self._mac}")

    async def ensure_connected(self, blocking: bool = True):
        """
        Trace connection attempts including guard rejection and cancellation
        """
        started_at = time.monotonic()
        outcome = "connected"
        _LOGGER.debug(
            "Connect started operation_id=%s mac=%s epoch=%s blocking=%s",
            OPERATION_ID.get() or "none",
            self._mac,
            self._connection_epoch,
            blocking
        )
        try:
            return await self._ensure_connected(blocking=blocking)
        except BaseException as error:
            outcome = type(error).__name__
            raise
        finally:
            _LOGGER.debug(
                "Connect finished operation_id=%s session_id=%s:%s outcome=%s elapsed_s=%.3f",
                OPERATION_ID.get() or "none",
                self._mac,
                self._connection_epoch,
                outcome,
                time.monotonic() - started_at
            )

    async def _ensure_connected(self, blocking: bool = True):
        """
        Acquire and authenticate a connection after transport guards
        """
        if self._type is None:
            if not await self.resolveIdentity():
                if not blocking:
                    raise BusyConnectionError(f"Device identity is not resolved yet: {self._mac}")
                raise BleakError(f"Device identity is not resolved yet: {self._mac}")

        # Fast path for background polling: do not start connect flow when the device
        # is not visible in HA BLE network cache. This reduces contention for multi-device setups.
        if not blocking:
            quick_device = self._get_ble_device()
            if quick_device is None:
                _LOGGER.debug(
                    "Skipping non-blocking connect for %s: device is not visible in HA BLE cache",
                    self._mac,
                )
                raise BusyConnectionError(f"Device is not visible in HA BLE cache: {self._mac}")

        async with self._connect_lock:
            settle_left = self._radio.settle_left()
            if settle_left > 0:
                if not blocking:
                    raise BusyConnectionError(
                        f"Radio settle in progress ({settle_left:.2f}s after disconnect)"
                    )
                await asyncio.sleep(settle_left)

            if not self._disconnect_done.is_set():
                if not blocking:
                    raise BusyConnectionError("Disconnect in progress")
                try:
                    await asyncio.wait_for(self._disconnect_done.wait(), timeout=5.0)
                except asyncio.TimeoutError as ex:
                    raise BleakError(f"Timed out waiting disconnect completion for {self._mac}") from ex

            is_connected = self._conn is not None and self._conn.is_connected
            if is_connected:
                if not self._notifications_enabled:
                    await self.enableNotification()
                return self

            wait_seconds = self._seconds_until_next_attempt()
            if wait_seconds > 0 and not blocking:
                _LOGGER.debug(
                    "Skipping non-blocking connect for %s due to reconnect backoff (%ss left)",
                    self._mac,
                    wait_seconds,
                )
                raise BusyConnectionError(f"Reconnect backoff is active for {wait_seconds}s")

            try:
                # BlueZ is sensitive to concurrent connect attempts across devices.
                await self._radio.prepare_connection(
                    client=self
                )
                settle_left = self._radio.settle_left()
                if settle_left > 0:
                    await asyncio.sleep(settle_left)
                connect_started = time.monotonic()
                self._device = await self._resolve_ble_device(attempts=12, delay=1.0) or self._device
                if self._device is not None:
                    self._connection_epoch += 1
                    epoch = self._connection_epoch
                    self._conn = await establish_connection(
                        BleakClient,
                        self._device,
                        self._name or self._mac,
                        max_attempts=2,
                        disconnected_callback=lambda client: self._handle_disconnect(client, epoch),
                    )
                else:
                    _LOGGER.debug(
                        "Device %s is not available in HA BLE cache yet, trying direct address connect",
                        self._mac,
                    )
                    self._connection_epoch += 1
                    epoch = self._connection_epoch
                    self._conn = BleakClient(
                        self._mac,
                        disconnected_callback=lambda client: self._handle_disconnect(client, epoch),
                    )
                    await self._conn.connect()
                connect_duration = time.monotonic() - connect_started
                _LOGGER.debug("BLE connected to %s in %.3fs", self._mac, connect_duration)
                self._record_connect_success(connect_duration)

                self._iter = 0
                self._available = True
                self._reset_backoff()
                notify_started = time.monotonic()
                await self.enableNotification()
                _LOGGER.debug("Notifications enabled for %s in %.3fs", self._mac, time.monotonic() - notify_started)
                await self.connectAfter()
                return self
            except asyncio.CancelledError:
                self._available = False
                await self.disconnect()
                raise
            except BleakOutOfConnectionSlotsError as ex:
                _LOGGER.warning("No BLE connection slots available for %s: %s", self._mac, ex)
                self._available = False
                self._record_connect_failure()
                self._schedule_backoff(visible_hint=self._get_ble_device() is not None)
                raise
            except BusyConnectionError:
                raise
            except BleakError as ex:
                self._available = False
                _LOGGER.debug("Device %s is not available for connection yet: %s", self._mac, ex)
                self._record_connect_failure()
                self._schedule_backoff(visible_hint=self._get_ble_device() is not None)
                await self.disconnect()
                raise
            except Exception as ex:
                _LOGGER.error('Unable to connect')
                _LOGGER.exception(ex)
                self._record_connect_failure()
                self._schedule_backoff(visible_hint=self._get_ble_device() is not None)
                await self.disconnect()
                raise ex

        return self

    def _handle_disconnect(self, _client, epoch: int):
        if epoch != self._connection_epoch:
            return

        self._available = False
        self._notifications_enabled = False
        self._conn = None
        if self._session_ended_callback is not None:
            self._session_ended_callback(epoch, unexpected=True)

    async def enableNotification(self):
        if self._conn is None:
            return

        try:
            await self._conn.get_services()
        except Exception:
            pass

        # On BlueZ + AcquireNotify direct CCCD writes are rejected. Let Bleak/BlueZ
        # handle enabling notifications internally via start_notify.
        try:
            epoch = self._connection_epoch

            def notification(handle, data):
                if epoch == self._connection_epoch and self._conn is not None:
                    self.handleNotification(handle, data)

            if self._session_started_callback is not None:
                self._session_started_callback(epoch)
            await self._conn.start_notify(UART_TX_CHAR_UUID, notification)
            self._notifications_enabled = True
        except BleakError as ex:
            message = str(ex)
            # BlueZ may report NotPermitted/Notify acquired when notifications are
            # already active on this characteristic. Treat as success and continue.
            if "Notify acquired" in message or "NotPermitted" in message:
                self._notifications_enabled = True
                _LOGGER.debug(
                    "Notifications already active for %s (%s), using existing AcquireNotify session",
                    self._mac,
                    message,
                )
                return
            raise

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.release_session()

    async def release_session(self):
        try:
            await self._release_session()
        finally:
            if self._gate_held:
                self._gate_held = False
                self._radio.gate.release()

    async def _release_session(self):
        should_schedule_disconnect = False
        release_global_radio = False
        handoff_disconnect_now = False
        async with self._session_lock:
            if self._session_users > 0:
                self._session_users -= 1
            should_schedule_disconnect = self._session_users == 0
            if should_schedule_disconnect and self._holds_global_radio:
                # Fast handoff: if another device is waiting for radio, release this
                # link immediately instead of waiting disconnect_delay.
                if self._radio.has_waiters:
                    handoff_disconnect_now = True
                    self._holds_global_radio = False
                else:
                    self._holds_global_radio = False
                    release_global_radio = True
            users = self._session_users

        if handoff_disconnect_now:
            _LOGGER.debug("Immediate radio handoff from %s: peer waiter detected", self._mac)
            disconnect_task = asyncio.create_task(self.disconnect())
            try:
                try:
                    await asyncio.shield(disconnect_task)
                except asyncio.CancelledError:
                    await disconnect_task
                    raise
            finally:
                self._radio.semaphore.release()
            return

        if release_global_radio:
            self._radio.semaphore.release()

        if should_schedule_disconnect and (self._disconnect_task is None or self._disconnect_task.done()):
            _LOGGER.debug("Scheduling delayed disconnect for %s in %ss", self._mac, self._disconnect_delay)
            self._disconnect_task = asyncio.create_task(self._delayed_disconnect())
        else:
            _LOGGER.debug("BLE session released for %s (users=%s)", self._mac, users)

    async def _delayed_disconnect(self):
        try:
            while True:
                remaining = self._disconnect_delay - (time.monotonic() - self._last_activity)
                if remaining > 0:
                    await asyncio.sleep(remaining)
                async with self._session_lock:
                    if self._session_users > 0:
                        return
                    if (time.monotonic() - self._last_activity) >= self._disconnect_delay:
                        break
            await self.disconnect()
        except asyncio.CancelledError:
            return

    async def disconnect(self):
        started_at = time.monotonic()
        session_id = f"{self._mac}:{self._connection_epoch}"
        outcome = "disconnected"
        _LOGGER.debug(
            "Disconnect started operation_id=%s session_id=%s",
            OPERATION_ID.get() or "none",
            session_id
        )
        try:
            current_task = asyncio.current_task()
            if (
                self._disconnect_task is not None
                and not self._disconnect_task.done()
                and self._disconnect_task is not current_task
            ):
                self._disconnect_task.cancel()
            self._disconnect_task = None
            self._disconnect_done.clear()
            conn = self._conn
            previous_epoch = self._connection_epoch
            self._connection_epoch += 1
            self._conn = None
            self._notifications_enabled = False
            if self._session_ended_callback is not None:
                self._session_ended_callback(previous_epoch)

            if conn is not None and conn.is_connected:
                # With AcquireNotify BlueZ closes the notify FD on disconnect; explicit
                # stop_notify is unnecessary and often raises. Simply disconnect.
                async with asyncio.timeout(5.0):
                    await conn.disconnect()
                self._radio.last_disconnect = time.monotonic()

            self._iter = 0
        except asyncio.CancelledError:
            outcome = "cancelled"
            _LOGGER.debug("disconnect cancelled for %s", self._mac)
            raise
        except Exception as ex:
            outcome = type(ex).__name__
            self._disconnect_fail_total += 1
            self._available = False
            _LOGGER.error('disconnect failed')
            _LOGGER.exception(ex)
            if conn is not None and conn.is_connected:
                self._conn = conn
            raise
        finally:
            self._disconnect_done.set()
            self._disconnect_last_ms = round((time.monotonic() - started_at) * 1000, 1)
            _LOGGER.debug(
                "Disconnect finished session_id=%s outcome=%s elapsed_s=%.3f",
                session_id,
                outcome,
                time.monotonic() - started_at
            )

    def handleNotification(self, handle, data):
        """
        Record callback boundaries and dispatch one complete notification
        """
        self._notification_count += 1
        boundaries_valid = len(data) >= 4 and data[0] == 0x55 and data[-1] == 0xAA
        self._notification_history.append({
            "received_at": time.monotonic(),
            "epoch": self._connection_epoch,
            "length": len(data),
            "boundaries_valid": boundaries_valid,
            "hex": data[:512].hex(),
            "capture_truncated": len(data) > 512
        })
        _LOGGER.debug(
            "BLE notification from %s epoch=%s length=%s full=%s",
            self._mac,
            self._connection_epoch,
            len(data),
            data.hex()
        )
        if not boundaries_valid:
            self._invalid_notification_count += 1
            _LOGGER.warning("Invalid notification frame from %s: %s", self._mac, data.hex())
            return

        arrData = wrap(binascii.b2a_hex(data).decode("utf-8"), 2)
        respType = arrData[2]

        _LOGGER.debug('NOTIF: handle: %s cmd: %s full: %s', str(handle), str(respType), str(arrData))

        if respType in self._callbacks:
            self._callbacks[respType](arrData)

    @property
    def mac(self):
        return self._mac

    def setCallback(self, respType, function):
        self._callbacks[str(respType)] = function

    def set_session_callbacks(self, *, started, ended):
        """
        Register local connection generation lifecycle callbacks
        """
        self._session_started_callback = started
        self._session_ended_callback = ended

    async def makeRequest(self, value):
        cmd = wrap(value, 2)
        _LOGGER.debug(
            "GATT write operation_id=%s session_id=%s:%s command=%s iterator=%s full=%s",
            OPERATION_ID.get() or "none",
            self._mac,
            self._connection_epoch,
            cmd[2],
            cmd[1],
            cmd
        )

        async with self._write_lock:
            self._last_activity = time.monotonic()
            if self._conn is None or not self._conn.is_connected:
                raise BleakError("BLE session ended before write")

            try:
                await self._conn.write_gatt_char(UART_RX_CHAR_UUID, binascii.a2b_hex(bytes(value, 'utf-8')), True)
                return True
            except (BleakError, OSError, TimeoutError):
                _LOGGER.exception("GATT write failed for %s on %s", cmd[2], self._mac)
                self._notifications_enabled = False

        return False

    @staticmethod
    def hexToDec(hexStr: str) -> int:
        return int.from_bytes(binascii.a2b_hex(bytes(hexStr, 'utf-8')), 'little')

    @staticmethod
    def decToHex(num: int) -> str:
        return num.to_bytes((num.bit_length() + 7) // 8, 'little').hex() or '00'

    def getHexNextIter(self) -> str:
        """
        Allocate the next one-byte sequence number with cyclic wraparound
        """
        current = self._iter
        self._iter = (current + 1) % 256
        return self.decToHex(current)

    async def connectAfter(self):
        if self._afterConnectCallback is not None:
            await self._afterConnectCallback(self)

    def setConnectAfter(self, func):
        self._afterConnectCallback = func

    def set_disconnect_delay(self, seconds: int) -> None:
        self._disconnect_delay = max(0, int(seconds))

    def health_snapshot(self) -> dict:
        ordered = sorted(self._connect_samples_ms)
        return {
            "notification_count": self._notification_count,
            "invalid_notification_count": self._invalid_notification_count,
            "notification_history": [dict(item) for item in self._notification_history],
            "connect_fail_streak": self._connect_fail_streak,
            "connect_fail_total": self._connect_fail_total,
            "connect_success_total": self._connect_success_total,
            "last_connect_ok_ts": self._last_connect_ok_ts,
            "last_connect_fail_ts": self._last_connect_fail_ts,
            "avg_connect_ms": round(self._avg_connect_ms, 1),
            "connect_latency_samples": len(ordered),
            "connect_latency_p50_ms": None if not ordered else round(ordered[round((len(ordered) - 1) * 0.5)], 1),
            "connect_latency_p95_ms": None if not ordered else round(ordered[round((len(ordered) - 1) * 0.95)], 1),
            "disconnect_last_ms": self._disconnect_last_ms,
            "disconnect_fail_total": self._disconnect_fail_total,
            "backoff_seconds": self._backoff_seconds,
        }
