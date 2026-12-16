"""Schedule device operations without interrupting an active operation."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import IntEnum
from itertools import count
import time
from typing import Any

from .tracing import OPERATION_ID, get_logger, next_operation_id

_LOGGER = get_logger(__name__)


class OperationPriority(IntEnum):
    HIGH = 0
    NORMAL = 1
    BACKGROUND = 2


class OperationReplaced(Exception):
    """An operation was replaced before it started"""


class OperationFailed(Exception):
    """An operation returned an explicit failure"""


class OperationDependencyFailed(Exception):
    """A prerequisite did not complete successfully"""

    def __init__(self, dependency: str, reason: BaseException) -> None:
        self.dependency = dependency
        self.reason = reason
        super().__init__(f"Dependency {dependency} failed: {reason}")


class DeviceUnregistered(Exception):
    """The device no longer accepts scheduled operations"""


class SchedulerStopped(Exception):
    """The scheduler has stopped accepting operations"""


class OperationTimedOut(Exception):
    """An active operation exceeded the scheduler execution limit"""

    def __init__(self, key: str, timeout: float) -> None:
        self.key = key
        self.timeout = timeout
        super().__init__(f"Operation {key} exceeded {timeout:g} seconds")


@dataclass(slots=True)
class _SchedulerMetrics:
    submitted: int = 0
    completed: int = 0
    failed: int = 0
    timed_out: int = 0
    replaced: int = 0
    last_error: str | None = None
    queue_wait: dict[OperationPriority, deque[float]] = field(default_factory=dict)
    execution: dict[OperationPriority, deque[float]] = field(default_factory=dict)


@dataclass(slots=True)
class _Operation:
    operation_id: str
    device: str
    key: str
    priority: OperationPriority
    order: int
    after: frozenset[str]
    dependencies: dict[str, _Operation]
    run: Callable[[], Awaitable[Any]]
    result: asyncio.Future[Any]
    coalescible: bool
    queued_at: float
    started_at: float | None = None
    waiters: int = 0


class Ready4SkyScheduler:
    """Serialize operations while coalescing pending device intentions"""

    def __init__(self, *, operation_timeout: float = 60.0) -> None:
        self._pending: dict[tuple[str, str], _Operation] = {}
        self._sequence = count()
        self._worker: asyncio.Task[None] | None = None
        self._active: _Operation | None = None
        self._active_done = asyncio.Event()
        self._active_done.set()
        self._unregistered: set[str] = set()
        self._closed = False
        self._operation_timeout = operation_timeout
        self._metrics: dict[str, _SchedulerMetrics] = {}

    def _device_metrics(self, device: str) -> _SchedulerMetrics:
        """
        Return mutable counters for one device
        """
        return self._metrics.setdefault(device, _SchedulerMetrics())

    async def submit(
        self,
        *,
        device: str,
        key: str,
        priority: OperationPriority,
        run: Callable[[], Awaitable[Any]],
        replaces: frozenset[str] = frozenset(),
        after: frozenset[str] = frozenset(),
        after_if_present: frozenset[str] = frozenset(),
        coalesce: bool = False,
        on_settled: Callable[[asyncio.Future[Any]], None] | None = None,
        limit: int = 32
    ) -> Any:
        """
        Queue an operation and wait for its result

        A result of False indicates failure; other return values are successful
        Dependencies refer to pending or active operations of the same device
        Coalescing is reserved for equivalent background reads
        """
        if self._closed:
            raise SchedulerStopped()
        if device in self._unregistered:
            raise DeviceUnregistered(device)

        if coalesce:
            if (
                priority != OperationPriority.BACKGROUND
                or replaces
                or after
                or after_if_present
            ):
                raise ValueError("Only independent background reads can be coalesced")
            existing = self._pending.get((device, key))
            if existing is None and self._active is not None:
                if self._active.device == device and self._active.key == key:
                    existing = self._active
            if existing is not None:
                if not existing.coalescible:
                    raise ValueError("A different operation already uses this key")
                if on_settled is not None:
                    existing.result.add_done_callback(on_settled)
                return await self._await_result(existing)

        replacement_keys = {(device, item) for item in replaces | {key}}
        bound_dependencies = {}
        for dependency in after | after_if_present:
            pending_dependency = self._pending.get((device, dependency))
            active_dependency = self._active if (
                self._active is not None
                and self._active.device == device
                and self._active.key == dependency
            ) else None
            target = pending_dependency or active_dependency
            if target is None:
                if dependency in after:
                    raise ValueError(
                        f"Dependency {dependency} is not pending or active"
                    )
                continue
            bound_dependencies[dependency] = target
        effective_after = frozenset(bound_dependencies)
        retained = len(self._pending) - sum(item in self._pending for item in replacement_keys)
        if retained >= limit:
            raise OverflowError("Ready4Sky scheduler queue is full")

        dependencies = {
            item.key: item.after
            for pending_key, item in self._pending.items()
            if item.device == device and pending_key not in replacement_keys
        }
        dependencies[key] = effective_after

        def visit(name: str, path: frozenset[str]) -> None:
            if name in path:
                raise ValueError("Cyclic scheduler dependencies")
            for dependency in dependencies.get(name, frozenset()):
                visit(dependency, path | {name})

        for name in dependencies:
            visit(name, frozenset())

        result = asyncio.get_running_loop().create_future()
        result.add_done_callback(self._consume_exception)
        if on_settled is not None:
            result.add_done_callback(on_settled)
        operation = _Operation(
            operation_id=next_operation_id(),
            device=device,
            key=key,
            priority=priority,
            order=next(self._sequence),
            after=effective_after,
            dependencies=bound_dependencies,
            run=run,
            result=result,
            coalescible=coalesce,
            queued_at=time.monotonic()
        )
        self._device_metrics(device).submitted += 1
        _LOGGER.debug(
            "Operation queued id=%s mac=%s key=%s priority=%s dependencies=%s",
            operation.operation_id,
            device,
            key,
            priority.name,
            [target.operation_id for target in bound_dependencies.values()]
        )
        result.add_done_callback(lambda future: self._log_settled(operation))
        removed = []
        for item in replacement_keys:
            old = self._pending.pop(item, None)
            if old is not None:
                error = OperationReplaced(old.key)
                old.result.set_exception(error)
                removed.append((old, error))
                self._device_metrics(old.device).replaced += 1
        self._pending[(device, key)] = operation
        for removed_operation, error in removed:
            self._fail_dependents(
                failed=removed_operation,
                reason=error
            )
        if self._worker is None:
            self._worker = asyncio.create_task(self._run())
        return await self._await_result(operation)

    async def _await_result(self, operation: _Operation) -> Any:
        """
        Wait without cancelling work shared with other callers
        """
        operation.waiters += 1
        cancelled = False
        waiter = asyncio.get_running_loop().create_future()

        def forward_result(result: asyncio.Future[Any]) -> None:
            """
            Forward completion without propagating caller cancellation
            """
            if waiter.done():
                return
            if result.cancelled():
                waiter.cancel()
                return
            error = result.exception()
            if error is not None:
                waiter.set_exception(error)
            else:
                waiter.set_result(result.result())

        operation.result.add_done_callback(forward_result)
        try:
            return await waiter
        except asyncio.CancelledError:
            cancelled = True
            raise
        finally:
            operation.result.remove_done_callback(forward_result)
            operation.waiters -= 1
            key = (operation.device, operation.key)
            if cancelled and operation.waiters == 0 and self._pending.get(key) is operation:
                del self._pending[key]
                operation.result.cancel()
                self._fail_dependents(
                    failed=operation,
                    reason=asyncio.CancelledError()
                )

    @staticmethod
    def _log_settled(operation: _Operation) -> None:
        """
        Record terminal results including work that never started
        """
        result = operation.result
        reason = "cancelled" if result.cancelled() else (
            type(result.exception()).__name__ if result.exception() else "success"
        )
        _LOGGER.debug(
            "Operation settled id=%s mac=%s key=%s reason=%s elapsed_s=%.3f started=%s",
            operation.operation_id,
            operation.device,
            operation.key,
            reason,
            time.monotonic() - operation.queued_at,
            operation.started_at is not None
        )

    def _fail_dependents(
        self,
        *,
        failed: _Operation,
        reason: BaseException
    ) -> None:
        """
        Reject pending dependents recursively for the same device
        """
        failures = [(failed, reason)]
        while failures:
            dependency, failure = failures.pop()
            for pending_key, operation in list(self._pending.items()):
                if not any(target is dependency for target in operation.dependencies.values()):
                    continue
                del self._pending[pending_key]
                error = OperationDependencyFailed(dependency.key, failure)
                operation.result.set_exception(error)
                failures.append((operation, error))

    @staticmethod
    def _consume_exception(result: asyncio.Future[Any]) -> None:
        """
        Consume errors when a caller stopped waiting after execution began
        """
        if not result.cancelled():
            result.exception()

    def _next(self) -> _Operation:
        """
        Choose priority and arrival order while respecting dependencies
        """
        candidates = [
            item for item in self._pending.values()
            if all(target.result.done() for target in item.dependencies.values())
        ]
        return min(candidates, key=lambda item: (item.priority, item.order))

    async def _run(self) -> None:
        """
        Run pending operations one at a time
        """
        try:
            while self._pending:
                operation = self._next()
                del self._pending[(operation.device, operation.key)]
                self._active = operation
                operation.started_at = time.monotonic()
                metrics = self._device_metrics(operation.device)
                metrics.queue_wait.setdefault(operation.priority, deque(maxlen=128)).append(
                    operation.started_at - operation.queued_at
                )
                self._active_done.clear()
                token = OPERATION_ID.set(operation.operation_id)
                _LOGGER.debug(
                    "Operation started mac=%s key=%s queue_wait_s=%.3f",
                    operation.device,
                    operation.key,
                    operation.started_at - operation.queued_at
                )
                try:
                    try:
                        async with asyncio.timeout(self._operation_timeout):
                            value = await operation.run()
                    except TimeoutError as error:
                        raise OperationTimedOut(
                            operation.key,
                            self._operation_timeout
                        ) from error
                    if value is False:
                        raise OperationFailed(operation.key)
                except asyncio.CancelledError:
                    if not operation.result.done():
                        operation.result.cancel()
                    self._fail_dependents(
                        failed=operation,
                        reason=asyncio.CancelledError()
                    )
                    if asyncio.current_task().cancelling():
                        self._reject_pending()
                        raise
                except Exception as error:
                    metrics = self._device_metrics(operation.device)
                    metrics.failed += 1
                    metrics.last_error = f"{type(error).__name__}: {error}"
                    if isinstance(error, OperationTimedOut):
                        metrics.timed_out += 1
                    if not operation.result.done():
                        operation.result.set_exception(error)
                    self._fail_dependents(
                        failed=operation,
                        reason=error
                    )
                else:
                    metrics = self._device_metrics(operation.device)
                    metrics.completed += 1
                    if not operation.result.done():
                        operation.result.set_result(value)
                finally:
                    OPERATION_ID.reset(token)
                    metrics.execution.setdefault(operation.priority, deque(maxlen=128)).append(
                        time.monotonic() - operation.started_at
                    )
                    self._active = None
                    self._active_done.set()
        finally:
            self._worker = None

    def _reject_pending(self) -> None:
        """
        Resolve every waiting operation when the worker is stopped
        """
        pending = tuple(self._pending.values())
        self._pending.clear()
        for operation in pending:
            operation.result.set_exception(SchedulerStopped())

    async def async_close(self) -> None:
        """
        Stop accepting work and wait for an active operation to finish
        """
        self._closed = True
        self._reject_pending()
        worker = self._worker
        if worker is not None:
            await asyncio.shield(worker)

    async def unregister(self, device: str) -> None:
        """
        Reject pending operations and wait for the active operation
        """
        self._unregistered.add(device)
        for key, operation in list(self._pending.items()):
            if operation.device == device:
                del self._pending[key]
                operation.result.set_exception(DeviceUnregistered(device))
        while self._active is not None and self._active.device == device:
            await self._active_done.wait()

    def register(self, device: str) -> None:
        """
        Allow a device to submit work after it has been set up
        """
        self._unregistered.discard(device)
        self._device_metrics(device)

    @staticmethod
    def _timing_statistics(samples: deque[float]) -> dict[str, int | float | None]:
        """
        Summarize the last 128 started or finished operations in seconds
        """
        ordered = sorted(samples)
        if not ordered:
            return {"samples": 0, "last": None, "p50": None, "p95": None, "max": None}
        return {
            "samples": len(samples),
            "last": round(samples[-1], 3),
            "p50": round(ordered[round((len(ordered) - 1) * 0.50)], 3),
            "p95": round(ordered[round((len(ordered) - 1) * 0.95)], 3),
            "max": round(ordered[-1], 3)
        }

    def diagnostics_snapshot(self, *, device: str) -> dict[str, Any]:
        """
        Return scheduler state without exposing operation payloads
        """
        now = time.monotonic()
        active = None
        if self._active is not None and self._active.device == device:
            active = {
                "operation_id": self._active.operation_id,
                "key": self._active.key,
                "priority": self._active.priority.name.lower(),
                "order": self._active.order,
                "dependencies": sorted(self._active.after),
                "waiters": self._active.waiters,
                "queue_wait_seconds": None if self._active.started_at is None else round(
                    self._active.started_at - self._active.queued_at,
                    3
                ),
                "active_seconds": None if self._active.started_at is None else round(
                    max(0.0, now - self._active.started_at),
                    3
                )
            }
        pending_operations = sorted(
            (
                operation
                for operation in self._pending.values()
                if operation.device == device
            ),
            key=lambda operation: (operation.priority, operation.order)
        )
        pending = [
            {
                "operation_id": operation.operation_id,
                "key": operation.key,
                "priority": operation.priority.name.lower(),
                "order": operation.order,
                "dependencies": sorted(operation.after),
                "waiters": operation.waiters,
                "queue_wait_seconds": round(
                    max(0.0, now - operation.queued_at),
                    3
                )
            }
            for operation in pending_operations
        ]
        metrics = self._device_metrics(device)
        return {
            "closed": self._closed,
            "registered": device not in self._unregistered,
            "operation_timeout_seconds": self._operation_timeout,
            "active": active,
            "pending": pending,
            "metrics": {
                "submitted": metrics.submitted,
                "completed": metrics.completed,
                "failed": metrics.failed,
                "timed_out": metrics.timed_out,
                "replaced": metrics.replaced,
                "last_error": metrics.last_error,
                "timing_seconds": {
                    priority.name.lower(): {
                        "queue_wait": self._timing_statistics(
                            metrics.queue_wait.get(priority, deque())
                        ),
                        "execution": self._timing_statistics(
                            metrics.execution.get(priority, deque())
                        )
                    }
                    for priority in OperationPriority
                }
            }
        }
