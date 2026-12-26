"""Open the configured workbook in its default application.

For a user whose sessions read an Excel workbook: the ``Edit workouts``
launcher (:mod:`.edit_workouts`) and the session view's «configure workouts
with Excel» end here. The workbook path comes from the same settings a session
uses, and the file is handed to the OS to open in whatever application owns
``.xlsx`` — Excel on a normal Windows PC. The program never edits the workbook
itself; it is read-only input.

The actual "open in the default app" call is Windows-only (``os.startfile``) and
sits behind a seam the tests replace, so the suite asserts which path is opened
without launching Excel.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Callable

from .output import use_utf8
from .settings import Settings, SettingsError, load_settings

Opener = Callable[[Path], None]


def default_opener() -> Opener:
    """The real "open in the default app" call for this platform.

    On Windows this is ``os.startfile``, which hands the file to whatever
    application is registered for its type (Excel for ``.xlsx``). Windows is the
    only supported platform; the other branches keep the seam exercisable off
    Windows rather than promising support there.
    """
    if sys.platform == "win32":
        return lambda path: os.startfile(os.fspath(path))  # type: ignore[attr-defined]
    launcher = "open" if sys.platform == "darwin" else "xdg-open"
    return lambda path: subprocess.Popen([launcher, os.fspath(path)])


def open_configured_workbook(
    settings: Settings | None = None,
    opener: Opener | None = None,
) -> int:
    """Open the configured workbook; return a process exit code.

    ``settings`` defaults to the loaded configuration (defaults plus ``.env``),
    so a ``WORKBOOK_PATH`` override is honoured exactly as a session honours it.
    A missing workbook, an unreadable ``.env``, or an opener that fails (e.g. the
    OS refuses to launch the file's application) is reported and yields a
    non-zero code rather than a traceback, because this is a double-click entry
    point with no terminal to read a stack trace in.
    """
    if settings is None:
        try:
            settings = load_settings()
        except SettingsError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    path = settings.workbook_path
    if not path.exists():
        print(f"error: workbook not found: {path}", file=sys.stderr)
        return 1
    if opener is None:
        opener = default_opener()
    try:
        opener(path)
    except OSError as exc:
        # The file exists but the OS could not open it (no app registered for
        # .xlsx, a locked file, a launch that failed). Report it plainly and exit
        # non-zero instead of dumping a traceback the double-click 'Edit workouts'
        # user has no terminal to read.
        print(f"error: could not open workbook: {exc}", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    use_utf8()
    return open_configured_workbook()


if __name__ == "__main__":
    raise SystemExit(main())
