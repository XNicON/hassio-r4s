"""Correlate scheduled work without relying on notification task context"""

from contextvars import ContextVar
from itertools import count
import logging


OPERATION_ID: ContextVar[str | None] = ContextVar("ready4sky_operation_id", default=None)
_SEQUENCE = count(1)


def next_operation_id() -> str:
    """
    Return a process-local identifier unique across scheduler instances
    """
    return f"op-{next(_SEQUENCE)}"


class OperationLogger(logging.LoggerAdapter):
    """
    Add execution context to synchronous logs within an operation
    """

    def process(self, msg, kwargs):
        """
        Preserve explicit correlation supplied by asynchronous callbacks
        """
        return f"operation_id={OPERATION_ID.get() or 'none'} {msg}", kwargs


def get_logger(name: str) -> OperationLogger:
    """
    Wrap a standard logger with operation correlation
    """
    return OperationLogger(logging.getLogger(name))
