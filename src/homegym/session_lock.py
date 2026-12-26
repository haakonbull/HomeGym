"""One workout at a time: a lock a session holds from startup to exit.

The session view's exclusive port (8231) refuses a second session only once
the first has bound it, and a session takes a moment to get there. Two quick
launcher clicks, or «Start workout» in the editor while a launcher session is
still starting, could each start one. This lock closes that gap: a session
takes it right after its settings load, before anything else.

**The lock** is an OS byte-range lock on an empty file, ``<session log>.lock``
beside the path :func:`.data_files.lock_log` gives: in the project root for a
log there or in ``user/``, else beside the log ``SESSION_LOG_PATH`` names. The
OS drops it when the process that holds it
ends, however it ends: a normal exit, a crash, a kill, Task Manager. After a
power cut no process holds it. So it can never go stale: the file may stay
behind, and that means nothing; only a live lock counts.

**Who takes it.** A session that speaks and records takes it. ``--plan-only``
and a ``--speed`` preview take none: they are checks, not workouts.

**Fail open.** A lock that cannot be used at all (a read-only folder, a file
system without locks) must never stop a session, which would be worse than
the bug it guards against. The session then starts without the lock, and
says so.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

ALREADY = "A workout is already starting or running."


class AlreadyStarting(Exception):
    """Another session holds the lock: it is starting or running."""

    def __init__(self) -> None:
        super().__init__(ALREADY)


def lock_path(session_log_path: Path) -> Path:
    """The lock file beside ``session_log_path``: for a session, the path
    :func:`.data_files.lock_log` gives."""
    path = Path(session_log_path)
    return path.with_name(path.name + ".lock")


class SessionLock:
    """The lock on one lock file. :meth:`acquire` takes it or says it is
    held; :meth:`release` lets it go. ``broken`` is the reason the lock could
    not be used at all, when that happened; the caller goes on without it."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.broken: str | None = None
        self._file = None

    @property
    def held(self) -> bool:
        return self._file is not None

    def acquire(self, wait: float = 0.0) -> bool:
        """Take the lock, trying for up to ``wait`` seconds. True when it is
        held now, or when the lock cannot be used at all (see ``broken``);
        False when another process holds it."""
        if self.held:
            return True
        try:
            file = open(self.path, "a+b")  # noqa: SIM115 (held until release)
        except OSError as exc:
            self.broken = f"cannot open {self.path}: {exc.strerror or exc}"
            return True
        deadline = time.monotonic() + wait
        while True:
            try:
                _lock(file)
            except _HELD:
                if time.monotonic() >= deadline:
                    file.close()
                    return False
                time.sleep(0.05)
                continue
            except OSError as exc:
                file.close()
                self.broken = f"cannot lock {self.path}: {exc.strerror or exc}"
                return True
            self._file = file
            return True

    def release(self) -> None:
        file, self._file = self._file, None
        if file is None:
            return
        try:
            _unlock(file)
        except OSError:
            pass  # closing the file drops the lock anyway
        finally:
            file.close()

    def __enter__(self) -> SessionLock:
        return self

    def __exit__(self, *exc) -> None:
        self.release()


def is_free(path: Path) -> bool:
    """Whether no session holds the lock: one try, no wait. A lock that
    cannot be used reads as free, so it never stops a start."""
    probe = SessionLock(path)
    try:
        return probe.acquire()
    finally:
        probe.release()


if sys.platform == "win32":
    import msvcrt

    # Byte 0, length 1: Windows locks it also in an empty file. LK_NBLCK
    # fails at once when another handle holds it (LK_LOCK would retry for
    # 10 s on its own); acquire() does its own short wait. Windows reports a
    # held byte as EACCES or EDEADLOCK.
    _HELD = (PermissionError,)

    def _lock(file) -> None:
        file.seek(0)
        try:
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if exc.errno in (13, 36):  # EACCES, EDEADLOCK: held by another
                raise PermissionError(exc.errno, exc.strerror) from exc
            raise

    def _unlock(file) -> None:
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    _HELD = (BlockingIOError,)

    def _lock(file) -> None:
        fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(file) -> None:
        fcntl.flock(file.fileno(), fcntl.LOCK_UN)
