"""The start lock: one workout at a time, and never a lock that stays.

Every lock here is in tmp_path. A second process holds it where it matters,
since Windows locks are per handle: a thread in this process would not show
what another session sees.
"""

from __future__ import annotations

import subprocess
import sys
import threading
import time

import pytest

from homegym.session_lock import (
    ALREADY,
    AlreadyStarting,
    SessionLock,
    is_free,
    lock_path,
)

# A second process: takes the lock, says so, and holds it until its stdin
# closes or it is killed.
HOLDER = r"""
import sys
from homegym.session_lock import SessionLock
lock = SessionLock(sys.argv[1])
print("held" if lock.acquire() and not lock.broken else "not held", flush=True)
sys.stdin.read()
"""


@pytest.fixture
def holder(tmp_path):
    """Start a process that holds the lock at a path; it is ended after."""
    started = []

    def start(path):
        process = subprocess.Popen(
            [sys.executable, "-c", HOLDER, str(path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        started.append(process)
        assert process.stdout.readline().strip() == "held"
        return process

    yield start
    for process in started:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)


def test_the_lock_file_sits_beside_the_session_log(tmp_path):
    log = tmp_path / "session_log.sqlite3"
    assert lock_path(log) == tmp_path / "session_log.sqlite3.lock"


def test_it_is_taken_and_let_go(tmp_path):
    path = lock_path(tmp_path / "log.sqlite3")
    with SessionLock(path) as lock:
        assert lock.acquire() and lock.held and lock.broken is None
        assert path.exists()
        assert not is_free(path)
    assert is_free(path)
    # The file stays behind, and means nothing: the lock is free.
    assert path.exists()


def test_a_second_handle_in_this_process_is_refused_too(tmp_path):
    path = tmp_path / "x.lock"
    with SessionLock(path) as first:
        assert first.acquire()
        second = SessionLock(path)
        assert second.acquire() is False
        assert not second.held


def test_another_process_holding_it_refuses_this_one(tmp_path, holder):
    path = tmp_path / "x.lock"
    process = holder(path)
    lock = SessionLock(path)
    began = time.monotonic()
    assert lock.acquire(wait=0.3) is False
    # It waited its own short time, LK_NBLCK in a loop, not Windows' 10 s.
    assert 0.25 <= time.monotonic() - began < 3
    assert not is_free(path)
    # The holder ends normally: the lock is free at once.
    process.stdin.close()
    process.wait(timeout=10)
    assert lock.acquire() and lock.held
    lock.release()


def test_a_killed_holder_leaves_no_lock_behind(tmp_path, holder):
    # A crash, kill -9 or Task Manager: the OS drops the lock with the process.
    path = tmp_path / "x.lock"
    process = holder(path)
    assert not is_free(path)
    process.kill()
    process.wait(timeout=10)
    assert path.exists()
    # Windows lets go of a killed process's locks a moment after it ends, so
    # take it the way a session does: with its short wait.
    lock = SessionLock(path)
    assert lock.acquire(wait=2) is True
    assert lock.held and lock.broken is None
    lock.release()


def test_a_lock_that_is_let_go_while_waiting_is_taken(tmp_path, holder):
    path = tmp_path / "x.lock"
    process = holder(path)
    lock = SessionLock(path)

    def let_go_soon():
        time.sleep(0.2)
        process.stdin.close()

    threading.Thread(target=let_go_soon, daemon=True).start()
    assert lock.acquire(wait=5) is True
    assert lock.held
    lock.release()


def test_a_lock_that_cannot_be_used_never_stops_a_start(tmp_path):
    # A folder that does not exist: the file cannot be opened. The session
    # goes on without the lock, and the reason is there to say so.
    path = tmp_path / "missing folder" / "x.lock"
    lock = SessionLock(path)
    assert lock.acquire() is True
    assert not lock.held
    assert "cannot open" in lock.broken
    assert is_free(path)
    lock.release()  # nothing to let go: no error


def test_the_refusal_says_what_is_going_on():
    assert (
        str(AlreadyStarting()) == ALREADY == "A workout is already starting or running."
    )
