"""What «Edit workouts» opens: the file a session reads, in the tool for it.

The ``Edit workouts`` launcher points here. It follows the source as a session
does (:func:`.first_run.source`): a session that reads a workbook gets the
workbook, opened in Excel (:mod:`.open_workbook`); a session that reads a
workout file gets the editor, which needs no Excel. When the editor is open
already, its page is opened again rather than a second editor started, which
could not get the port.

:func:`start_editor` starts an editor with no window for anyone who then opens
its page, and returns once it answers. That one has no Ctrl+C, so it stops by
itself once no page has asked for :data:`IDLE_EXIT_MINUTES` (an open page asks
every 30 seconds).

:func:`open_homegym` is what the icon on the Start menu does: the page of the
session when one runs, else the editor's.

An open editor may belong to another HomeGym folder, since each folder has its
own files but the port is one for the PC. That one's page is never opened for
this folder: :func:`editor_running` raises :class:`AnotherEditor` for it.

Nothing here edits a file. The editor makes the default workout file from the
example the first time (:func:`.edit.first_workout_file`).
"""

from __future__ import annotations

import contextlib
import dataclasses
import html
import http.client
import io
import locale
import re
import shutil
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Callable

from . import data_files, edit, first_run, session_lock
from .open_workbook import open_configured_workbook
from .output import use_utf8
from .session_lock import lock_path
from .settings import PROJECT_ROOT, Settings, SettingsError, load_settings

# How long an editor started with no window waits for a page before it stops.
# An open page asks every 30 seconds, and a browser slows the timers of a tab
# in the background to about once a minute, so this leaves a wide margin.
IDLE_EXIT_MINUTES = 20
# The editor with no window: no arguments but its end, so it reads the
# settings as the launcher does and edits the file a session reads.
EDITOR_COMMAND = [
    sys.executable,
    "-m",
    "homegym.edit",
    "--idle-exit",
    str(IDLE_EXIT_MINUTES),
]
# Where that editor prints: it has no console. Never the session's own log.
EDITOR_OUTPUT = PROJECT_ROOT / "last_editor.log"

# The mark of the editor's page (edit.render_page), so another program on the
# port is never taken for it; and where that page names its workout file and
# its HomeGym folder.
EDITOR_MARK = 'name="edit-token"'
_NAMED = re.compile(r'<meta name="edit-(file|folder)" content="([^"]*)">')


def editor_url(settings: Settings) -> str:
    return f"http://127.0.0.1:{settings.editor_port}/"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is no editor: it is refused, never followed."""

    def redirect_request(self, *args, **kwargs):
        return None


# Straight to 127.0.0.1: no proxy from the system's settings, no redirects.
_LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


class NotOpened(Exception):
    """HomeGym could not be opened; the message says why, for the user."""


class EditorNotStarted(NotOpened):
    """The editor did not come up; the message says why, for the user."""


class AnotherEditor(NotOpened):
    """The editor that is open has another workout file than ours: it belongs
    to another HomeGym folder, as a rule. The message says which, and
    ``brief`` says it in one line, for the page of a session that is over."""

    def __init__(self, url: str, file: str | None, folder: str | None) -> None:
        stop = "with the \u2715 at the top right of its page"
        if file is None or folder is None:
            what = (
                "A HomeGym from an older version is open, and does not say which "
                "folder it is in.\nIt may be this one, from before an update."
            )
            stop = f"{stop}, or by closing its window"
            brief = "a HomeGym from an older version is open"
        elif first_run.same_file(Path(folder), PROJECT_ROOT):
            what = f"The editor is open with another workout file:\n{file}"
            brief = f"the editor is open with another workout file, {file}"
        else:
            what = (
                f"The HomeGym in another folder is open:\n{folder}\n"
                f"Its editor has the workout file {file}"
            )
            brief = f"the HomeGym in another folder is open, {folder}"
        self.brief = (
            f"The editor could not be opened: {brief}. Stop that one first, "
            f"{stop}. Then double-click Edit workouts in this session's own "
            f"HomeGym folder."
        )
        super().__init__(
            f"{what}\n"
            f"Stop it first, {stop}: {url}\n"
            f"A workout that is running is cancelled too. Then try again."
        )


def editor_running(settings: Settings, timeout: float = 1.0) -> bool:
    """Whether the editor serves its page on ``EDITOR_PORT`` now, with the
    workout file these settings name. Raises :class:`AnotherEditor` when the
    editor there has another file."""
    try:
        with _LOCAL.open(editor_url(settings), timeout=timeout) as reply:
            if reply.status != 200:
                return False
            page = reply.read(64 * 1024).decode("utf-8", "replace")
    except (OSError, ValueError, http.client.HTTPException):
        return False
    if EDITOR_MARK not in page:
        return False
    named = {name: html.unescape(value) for name, value in _NAMED.findall(page)}
    # Neither is there in an editor from before it could say.
    file, folder = named.get("file"), named.get("folder")
    if file is None or not first_run.same_file(
        Path(file), first_run.workouts_file(settings)
    ):
        raise AnotherEditor(editor_url(settings), file, folder)
    return True


def editor_command() -> list[str]:
    """What :func:`start_editor` runs. Through uv when it is found, so what a
    new version needs is fetched first; else with the Python this runs on.
    It opens no page: that is for the caller."""
    uv = shutil.which("uv")
    if uv is not None:
        python = [uv, "run", "python"]
    else:
        # pythonw.exe has no output of its own: the editor gets python.exe,
        # which lies beside it.
        python = [str(Path(sys.executable).with_name("python.exe"))]
        if not Path(python[0]).is_file():
            python = [sys.executable]
    return [*python, *EDITOR_COMMAND[1:], "--no-browser"]


def start_editor(
    settings: Settings,
    timeout: float = 120.0,
    starter: Callable[..., object] = edit.start_detached,
    running: Callable[[Settings], bool] = editor_running,
    sleep: Callable[[float], object] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """Start the editor with no window, wait until it answers, and return the
    address of its page. It lives on when the caller ends, and stops by itself
    :data:`IDLE_EXIT_MINUTES` after its page is closed. When another start got
    the port first, that editor is as good, and its address is the same.

    Raises :class:`AnotherEditor` when that one has another workout file, and
    :class:`EditorNotStarted` when the editor ends without answering,
    or has not answered in ``timeout`` seconds: the first start of a new
    version may have to fetch something."""
    try:
        process = starter(editor_command(), EDITOR_OUTPUT)
    except OSError as exc:
        raise EditorNotStarted(
            f"The editor could not be started: {exc.strerror or exc}"
        ) from exc
    deadline = clock() + timeout
    while True:
        # Asked before the look for an answer: an editor that ended because
        # another has the port must still find that one.
        ended = process.poll() is not None
        if running(settings):
            return editor_url(settings)
        if ended:
            raise EditorNotStarted(
                f"The editor could not start.\n\n{_last_lines(EDITOR_OUTPUT)}".strip()
            )
        if clock() >= deadline:
            raise EditorNotStarted(
                f"The editor has not answered in {timeout:g} seconds. It may "
                f"still be starting: try again in a moment. What it prints is "
                f"in {EDITOR_OUTPUT}."
            )
        sleep(0.1)


def _last_lines(path: Path, count: int = 8) -> str:
    """The end of what a program printed to ``path``; empty when it cannot be
    read. uv writes UTF-8, and Python what Windows is set to."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return ""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode(locale.getpreferredencoding(False), "replace")
    return "\n".join(text.strip().splitlines()[-count:])


def reads_workbook(settings: Settings) -> bool:
    """Whether a session reads a workbook rather than a workout file."""
    return first_run.source(settings).suffix.lower() != ".json"


# How long the icon waits for a session that is starting, or that is closing
# after its page is gone. Both hold the start lock meanwhile: a second or two
# as a rule, but about 20 when a closing session waits for an editor that hangs.
SESSION_WAIT = 25.0


def _no_session_holds_the_lock(settings: Settings) -> bool:
    return session_lock.is_free(lock_path(data_files.lock_log(settings)))


def open_homegym(
    settings: Settings,
    browser: Callable[[str], object] = webbrowser.open,
    session: Callable[[int], bool] = edit.session_running,
    lock_free: Callable[[Settings], bool] = _no_session_holds_the_lock,
    running: Callable[[Settings], bool] = editor_running,
    start: Callable[[Settings], str] = start_editor,
    workbook: Callable[[Settings], int] = open_configured_workbook,
    sleep: Callable[[float], object] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """For the icon: open the session's page when a session runs, with its
    stop button; else the workbook when sessions read one; else the editor's
    page, starting the editor when it is not up. Raises :class:`NotOpened`."""
    deadline = clock() + SESSION_WAIT
    while True:
        if session(settings.webview_port):
            _open_page(f"http://127.0.0.1:{settings.webview_port}/", browser)
            return
        if lock_free(settings):
            break
        if clock() >= deadline:
            raise NotOpened(
                "A workout is running, starting or closing, but its page does "
                "not answer. If the voice is still speaking, the workout goes on "
                "without a page. If not, wait a moment and try again."
            )
        sleep(0.2)
    if reads_workbook(settings):
        book = first_run.source(settings)
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            code = workbook(dataclasses.replace(settings, workbook_path=book))
        if code != 0:
            raise NotOpened(said.getvalue().strip() or f"Could not open {book}.")
        return
    _open_page(editor_url(settings) if running(settings) else start(settings), browser)


def _open_page(url: str, browser: Callable[[str], object]) -> None:
    try:
        opened = browser(url)
    except Exception as exc:  # noqa: BLE001 - whatever it is, the user must see it
        raise NotOpened(f"No browser could be opened ({exc}). Open {url}") from exc
    if not opened:
        raise NotOpened(f"No browser could be opened. Open {url}")


def main(
    argv: list[str] | None = None,
    running: Callable[[Settings], bool] = editor_running,
    browser: Callable[[str], object] = webbrowser.open,
) -> int:
    """For the launcher: the workbook in Excel when a session reads one; else
    the editor's page when it runs; else the editor, here, until Ctrl+C."""
    use_utf8()
    try:
        settings = load_settings()
    except SettingsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if reads_workbook(settings):
        # WORKOUTS_PATH may name a workbook too: open the one a session reads.
        book = first_run.source(settings)
        print(f"A session reads the workbook {book}: opening it.")
        return open_configured_workbook(
            dataclasses.replace(settings, workbook_path=book)
        )
    try:
        open_already = running(settings)
    except AnotherEditor as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if open_already:
        print(f"The editor is open already: {editor_url(settings)}")
        browser(editor_url(settings))
        return 0
    return edit.main([] if argv is None else argv)


if __name__ == "__main__":
    raise SystemExit(main())
