"""Outcomes of a Ready4Sky control exchange"""


class CommandError(Exception):
    """
    A command failed after reaching the transport
    """


class CommandRejected(CommandError):
    """
    The device returned a negative application acknowledgement
    """


class CommandOutcomeUnknown(CommandError):
    """
    The device may have acted but confirmation is missing
    """


class UnsupportedCommandError(Exception):
    """
    A protocol command was routed to an incompatible device family
    """
