"""Keeps the machine awake, so a session survives being left alone.

A workout runs unattended for its full length — nobody touches the keyboard for
45 minutes — so Windows must not sleep the machine or blank the display into
silence while a session is running. This wraps a session in a request that keeps
the system and the display awake, and restores normal power behavior when the
session ends, whether it ended cleanly or by an exception.

The real request is Windows-only (``SetThreadExecutionState`` via ctypes); off
Windows the whole thing is a no-op behind a seam the tests replace, so the suite
asserts the acquire/release contract without touching real power state.
"""

from __future__ import annotations

import sys
from contextlib import contextmanager
from typing import Iterator, Protocol

# Flags for SetThreadExecutionState (winbase.h). ES_CONTINUOUS makes the state
# stick until the next call rather than resetting after one check; combined with
# the system and display flags it keeps both the machine and the screen awake.
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002


class PowerRequest(Protocol):
    """The slice of the OS power API :func:`keep_awake` needs.

    ``acquire`` asks the machine to stay awake (system and display); ``release``
    restores normal power behavior. Tests implement this with a fake; the real
    implementation is :class:`WindowsPowerRequest`.
    """

    def acquire(self) -> None:
        """Ask the machine to keep the system and display awake."""
        ...

    def release(self) -> None:
        """Restore normal power behavior."""
        ...


class WindowsPowerRequest:
    """The real request: ``SetThreadExecutionState`` via ctypes (Windows only).

    ctypes is imported lazily inside the methods so merely importing this module
    on any platform never touches the Windows API.
    """

    def acquire(self) -> None:
        import ctypes

        ctypes.windll.kernel32.SetThreadExecutionState(
            ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
        )

    def release(self) -> None:
        import ctypes

        # ES_CONTINUOUS on its own clears the system/display requirements and
        # lets the machine follow its normal power policy again.
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)


class NullPowerRequest:
    """A no-op request for platforms without ``SetThreadExecutionState``.

    Windows is the only supported platform, so everywhere else keep-awake is
    simply absent rather than an error.
    """

    def acquire(self) -> None:
        pass

    def release(self) -> None:
        pass


def default_power_request() -> PowerRequest:
    """The real Windows request on Windows, a no-op everywhere else."""
    if sys.platform == "win32":
        return WindowsPowerRequest()
    return NullPowerRequest()


@contextmanager
def keep_awake(power: PowerRequest | None = None) -> Iterator[None]:
    """Keep the machine awake for the duration of the ``with`` block.

    Acquires on enter and releases on exit — including when the block raises, so
    a session that dies mid-run still restores normal power behavior rather than
    leaving the machine pinned awake. ``power`` defaults to the real request on
    Windows and a no-op elsewhere; tests pass a fake.
    """
    if power is None:
        power = default_power_request()
    power.acquire()
    try:
        yield
    finally:
        power.release()
