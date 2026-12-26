"""The session survives being left alone.

The :func:`keep_awake` context manager must acquire a keep-awake request before
the wrapped work begins and release it after the work finishes — even when the
work raises — so a session that dies mid-run still restores normal power
behavior. The real request talks to Windows via ctypes; every test here drops in
a fake that records ``acquire``/``release`` into a shared event log, so the
acquire/release contract is asserted without ever touching real power state.
"""

from __future__ import annotations

import pytest

from homegym.keep_awake import (
    ES_CONTINUOUS,
    ES_DISPLAY_REQUIRED,
    ES_SYSTEM_REQUIRED,
    NullPowerRequest,
    keep_awake,
)


class RecordingPower:
    """A fake power request logging its calls into a shared events list."""

    def __init__(self, events: list) -> None:
        self.events = events

    def acquire(self) -> None:
        self.events.append("acquire")

    def release(self) -> None:
        self.events.append("release")


def test_acquires_before_the_body_and_releases_after_completion():
    events: list = []
    power = RecordingPower(events)
    with keep_awake(power):
        events.append("body")
    assert events == ["acquire", "body", "release"]


def test_releases_after_an_injected_error():
    events: list = []
    power = RecordingPower(events)
    with pytest.raises(RuntimeError):
        with keep_awake(power):
            events.append("body")
            raise RuntimeError("boom mid-session")
    # The request was still released despite the error, and only once.
    assert events == ["acquire", "body", "release"]


def test_null_request_is_a_harmless_no_op_off_windows():
    # Off Windows the default is a no-op that neither errors nor changes power.
    power = NullPowerRequest()
    with keep_awake(power):
        pass  # nothing to assert beyond "this does not raise"


def test_execution_state_flags_keep_system_and_display_awake():
    # The awake request combines the system and display requirements with the
    # continuous flag; release drops both and keeps only continuous. These are
    # the documented Win32 constants, asserted so a typo in a flag is caught.
    assert ES_CONTINUOUS == 0x80000000
    assert ES_SYSTEM_REQUIRED == 0x00000001
    assert ES_DISPLAY_REQUIRED == 0x00000002
    awake = ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
    assert awake & ES_SYSTEM_REQUIRED
    assert awake & ES_DISPLAY_REQUIRED
