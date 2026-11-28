"""Shared exception used for cooperative batch cancellation."""


class StoppedError(Exception):
    """Raised when /stop interrupts an in-flight account."""
