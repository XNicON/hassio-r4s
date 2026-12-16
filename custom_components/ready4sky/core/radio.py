"""Own the conservative Ready4Sky radio lease for one Home Assistant instance"""

import asyncio
from collections import deque
import time

from .const import DOMAIN


class BusyConnectionError(Exception):
    """Report resource contention without declaring a device unavailable"""


class _SessionGate:
    """Serialize sessions and give pending pairing attempts priority"""

    def __init__(self) -> None:
        self._active = False
        self._pairing_waiters = deque()
        self._session_waiters = deque()

    async def acquire(self, *, pairing: bool, blocking: bool) -> None:
        """
        Reserve the next available session without interrupting current work
        """
        if not self._active and (pairing or not self._pairing_waiters):
            self._active = True
            return
        if not blocking:
            raise BusyConnectionError("Ready4Sky session is busy or pairing is pending")
        waiter = asyncio.get_running_loop().create_future()
        queue = self._pairing_waiters if pairing else self._session_waiters
        queue.append(waiter)
        try:
            await waiter
        except BaseException:
            if waiter.done() and not waiter.cancelled():
                self.release()
            else:
                waiter.cancel()
                if waiter in queue:
                    queue.remove(waiter)
            raise

    def release(self) -> None:
        """
        Transfer ownership to a pairing waiter first, then a normal session
        """
        for queue in (self._pairing_waiters, self._session_waiters):
            while queue:
                waiter = queue.popleft()
                if not waiter.done():
                    waiter.set_result(None)
                    return
        self._active = False



class Ready4SkyRadio:
    """Coordinate pairing, session ownership and idle connection handoff"""

    def __init__(self) -> None:
        self.gate = _SessionGate()
        self.semaphore = asyncio.Semaphore(1)
        self.owner = None
        self.last_disconnect = 0.0
        self.settle_seconds = 0.8
        self.closed = False

    @property
    def has_waiters(self) -> bool:
        """
        Detect queued sessions including pairing attempts
        """
        return any(not item.done() for item in (
            *self.gate._pairing_waiters,
            *self.gate._session_waiters
        ))

    async def prepare_connection(self, *, client) -> None:
        """
        Close the previous idle lease before transferring the physical link
        """
        if self.closed:
            raise RuntimeError("Ready4Sky radio is closed")
        previous = self.owner
        if previous is not None and previous is not client:
            if (
                await previous._session_users_count() > 0
                or previous._write_lock.locked()
                or previous._connect_lock.locked()
            ):
                raise BusyConnectionError("Previous Ready4Sky session is active")
            cleanup = asyncio.create_task(previous.disconnect())
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                await cleanup
                raise
        self.owner = client

    async def async_close(self) -> None:
        """
        Drain the active session and disconnect its remaining idle link
        """
        self.closed = True
        await self.gate.acquire(pairing=True, blocking=True)
        try:
            if self.owner is not None:
                await self.owner.disconnect()
                self.owner = None
        finally:
            self.gate.release()

    def settle_left(self) -> float:
        """
        Return the remaining delay after physical disconnection
        """
        return max(0.0, self.settle_seconds - (time.monotonic() - self.last_disconnect))


def get_radio(hass) -> Ready4SkyRadio:
    """Return the domain radio manager or an isolated standalone transport"""
    if hass is None:
        return Ready4SkyRadio()
    data = hass.data.setdefault(DOMAIN, {})
    if "radio" not in data:
        data["radio"] = Ready4SkyRadio()
    return data["radio"]
