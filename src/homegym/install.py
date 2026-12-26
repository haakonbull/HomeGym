"""Set HomeGym up and check that it works, one line for each thing.

``Install HomeGym.bat`` runs this, after uv has fetched what the program needs.
It makes the workout file from the example when there is none, as the first
session would, looks at everything a session and the editor need, and puts the
icon on the Start menu. It can be run again at any time: a workout file that is
there is never changed, nothing is spoken, and outside this folder only the
shortcut is written.

Every check is the program's own: what is refused here is what a session would
refuse, in the same words. The marks: ``OK``; ``!!``, look at this, but
HomeGym works; ``XX``, this must be fixed first.
"""

from __future__ import annotations

import http.server
import os
import platform
import random
import sys
import uuid
from pathlib import Path
from typing import Callable

from . import data_files, edit, edit_workouts, first_run, speech, start_menu
from . import main as session
from .content import MalformedWorkbookError, selected_stretch_block, selected_workout
from .exclusive_server import ExclusiveServer
from .output import use_utf8
from .resolve import resolve_workout
from .session_lock import SessionLock
from .settings import PROJECT_ROOT, Settings, SettingsError, load_settings

OK, LOOK, STOP = "OK", "!!", "XX"

READY = "HomeGym is ready."
READY_BUT = "HomeGym is ready, but look at the lines marked !! above."
OPEN_THE_EDITOR = """\
Press the Windows key, write HomeGym and press Enter. The editor opens in your
browser, and Start workout is on its first page.
Or double-click Start workout in this folder."""
NO_SESSION_PAGE = """\
To train, double-click Start workout in this folder.
To change your workouts, press the Windows key, write HomeGym and press Enter."""
NO_EDITOR = """\
To train, double-click Start workout in this folder. The HomeGym icon opens the
editor when the line about it above is fixed."""
OPEN_THE_WORKBOOK = """\
To train, double-click Start workout in this folder.
To change your workouts, press the Windows key, write HomeGym and press Enter.
Your workbook opens."""
ANOTHER = "Another Install HomeGym is running. This one waits until it is done."
STILL_ANOTHER = (
    "Another Install HomeGym is still running. Close its window, then run this again."
)
# How long this one waits for the other: it takes seconds.
ANOTHER_WAIT = 60.0
AGAIN = "If you move this folder, or something stops working, run this again."
NOT_READY = "HomeGym is not ready. Fix the line marked XX, then run this again."
CHANGE_VOICE = "You can pick another in the editor, under the gear."
CHANGE_VOICE_BY_HAND = (
    f"To pick another, set VOICE in {first_run.SETTINGS_FILE} in this folder:\n"
    "«Choosing a voice» in docs/manual.md says how."
)
NO_VOICE = (
    "This PC has no voice the program can use, so a workout cannot run.\n"
    "«Choosing a voice» in docs/manual.md says how to add one in Windows."
)


class Report:
    """Says each result as it comes, and keeps the marks for the end."""

    def __init__(self, say: Callable[[str], object]) -> None:
        self._say = say
        self.marks: list[str] = []

    def __call__(self, mark: str, text: str) -> None:
        self.marks.append(mark)
        first, *rest = text.splitlines() or [""]
        self._say(f"{mark}  {first}")
        for line in rest:
            self._say(f"    {line}")

    def end(self, how: str = OPEN_THE_EDITOR) -> int:
        """The last words, with ``how`` to go on when it is ready."""
        self._say("")
        if STOP in self.marks:
            self._say(NOT_READY)
            return 1
        self._say(READY_BUT if LOOK in self.marks else READY)
        for line in [*how.splitlines(), AGAIN]:
            self._say(line)
        return 0


def port_free(port: int) -> bool:
    """Whether a page of HomeGym could be served on ``port``: tried with the
    server they both use, and let go of at once."""
    try:
        server = ExclusiveServer(
            ("127.0.0.1", port), http.server.BaseHTTPRequestHandler
        )
    except OSError:
        return False
    server.server_close()
    return True


def main(
    say: Callable[[str], object] = print,
    engine: Callable[[], speech.SpeechEngine] | None = None,
    session_running: Callable[[int], bool] = edit.session_running,
    editor_running: Callable[[Settings], bool] = edit_workouts.editor_running,
    free: Callable[[int], bool] = port_free,
    make_icon: Callable[[], Path | None] | None = None,
    lock: SessionLock | None = None,
) -> int:
    """Go through it all. 0 when HomeGym is ready, 1 when something must be
    fixed first. One at a time: two at once would both make the workout file,
    and each would find the other on the ports."""
    use_utf8()
    if lock is None:
        lock = SessionLock(Path(sys.prefix) / "install.lock")  # in .venv
    if not lock.acquire():
        say(ANOTHER)
        if not lock.acquire(wait=ANOTHER_WAIT):
            say(STILL_ANOTHER)
            return 1
    try:
        return _go_through(
            Report(say), engine, session_running, editor_running, free, make_icon
        )
    finally:
        lock.release()


def _go_through(
    report: Report,
    engine: Callable[[], speech.SpeechEngine] | None,
    session_running: Callable[[int], bool],
    editor_running: Callable[[Settings], bool],
    free: Callable[[int], bool],
    make_icon: Callable[[], Path | None] | None,
) -> int:
    report(OK, f"Python {platform.python_version()}")
    found = _files(report)
    if found is None:
        # Nothing below can be known without the settings, and an icon that
        # opens an error is no help.
        return report.end()
    settings, source = found
    workbook = source.suffix.lower() != ".json"
    _can_be_saved(report, settings, None if workbook else source)
    change = CHANGE_VOICE_BY_HAND if workbook else CHANGE_VOICE
    _voice(report, settings, speech.SapiEngine if engine is None else engine, change)
    page = _session_port(report, settings, session_running, free)
    # Sessions that read a workbook have no editor: the icon opens the workbook.
    editor = workbook or _editor_port(report, settings, editor_running, free)
    _icon(report, _make_icon if make_icon is None else make_icon)
    if workbook:
        return report.end(OPEN_THE_WORKBOOK)
    if not editor:
        return report.end(NO_EDITOR)
    # The editor starts no session without its page.
    return report.end(OPEN_THE_EDITOR if page else NO_SESSION_PAGE)


def _files(report: Report) -> tuple[Settings, Path] | None:
    """The workout file, made when it is not there, and the settings: read as
    a session reads them at its start. The settings, and the file sessions
    read; None when a session would refuse."""
    try:
        settings = load_settings()
        source = session.workouts_source(settings)
        log_note = data_files.log_note(settings, source)
        settings = data_files.for_file(settings, source)
        source, made = session.first_start(settings, source, writes=True)
        settings, _ = session.settings_with_file(settings, source)
        content, _ = session.read_source(source)
        rng = random.Random()
        workout = selected_workout(content, rng)
        selected_stretch_block(content)
        resolve_workout(workout, content.default_values, settings, rng=rng)
    except (SettingsError, MalformedWorkbookError, OSError) as exc:
        report(STOP, str(exc))
        return None
    if made:
        report(OK, f"Your workout file was made from the example:\n{source}")
    elif source.suffix.lower() != ".json":
        report(OK, f"Your workbook is there, and was not changed:\n{source}")
    else:
        report(OK, f"Your workout file is there, and was not changed:\n{source}")
    report(OK, "The workouts and the settings can be read")
    if log_note is not None:
        report(LOOK, f"{log_note[0].upper()}{log_note[1:]}")
    return settings, source


def _can_be_saved(report: Report, settings: Settings, workouts: Path | None) -> None:
    """The workout file and the training log can be written, tried without
    changing them. ``workouts`` is None for a workbook, which is only read."""
    log = settings.session_log_path
    parts = [("no training would be recorded", log)]
    if workouts is not None:
        parts.insert(0, ("no change to your workouts would be saved", workouts))
    refused: dict[tuple[Path, str], list[str]] = {}
    for loss, path in parts:
        found = _not_writable(path)
        if found is not None:
            refused.setdefault(found, []).append(loss)
    for (path, why), losses in refused.items():
        report(
            STOP,
            f"HomeGym cannot write here, so {' and '.join(losses)}:\n"
            f"{path} ({why})\n{_make_writable(path, why)}",
        )
    if not refused:
        report(OK, "Your workouts and your training can be saved")


READ_ONLY = "marked Read-only"


def _make_writable(path: Path, why: str) -> str:
    """What to do about ``path``, which :func:`_not_writable` named."""
    if why == READ_ONLY:
        return "Right-click the file, choose Properties and take away Read-only."
    if path.resolve().is_relative_to(PROJECT_ROOT.resolve()):
        return (
            "Move the HomeGym folder to a place of your own, such as your\n"
            "Windows user folder."
        )
    return (
        f"{first_run.SETTINGS_FILE} in the HomeGym folder names this place, with\n"
        f"WORKOUTS_PATH or SESSION_LOG_PATH. Name one there that you can write in."
    )


def _not_writable(path: Path) -> tuple[Path, str] | None:
    """What of ``path`` cannot be written, the file or its folder, and why;
    None when it can. Nothing is changed, and nothing is left behind. The file
    itself is not opened: a save at that moment could not replace it."""
    # A folder that is not there yet is made by the first session.
    folder = next((p for p in path.parents if p.exists()), path.parent)
    try:
        _try_a_file_in(folder)
    except OSError as exc:
        return folder, exc.strerror or str(exc)
    if path.exists() and not os.access(path, os.W_OK):  # on Windows: the mark
        return path, READ_ONLY
    return None


def _try_a_file_in(folder: Path) -> None:
    """Make an empty file in ``folder`` that is gone again at once: on Windows
    the file system takes it away itself, also if this is stopped right here."""
    name = folder / f"homegym-{uuid.uuid4().hex}.tmp"
    flags = os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, "O_TEMPORARY", 0)
    os.close(os.open(name, flags))
    if not hasattr(os, "O_TEMPORARY"):
        name.unlink()


def _voice(
    report: Report,
    settings: Settings,
    engine: Callable[[], speech.SpeechEngine],
    change: str,
) -> None:
    """The voice a session would use, and how to ``change`` it. Nothing is said
    out loud."""
    try:
        voices = engine()
        if not voices.voices():
            report(STOP, NO_VOICE)
            return
        speaker = speech.make_speaker(settings, voices)
        name, language = voices.voice_name(), voices.voice_language()
    except Exception as exc:  # noqa: BLE001 (any COM failure: no session can speak)
        report(STOP, f"The voice of this PC cannot be used: {exc}")
        return
    if speaker.missing_voice:
        missing = speaker.missing_voice
        report(LOOK, f"{missing[0].upper()}{missing[1:]}\n{change}")
        return
    # Most names in Windows end with the language.
    if language and language.casefold() not in name.casefold():
        name = f"{name}, {language}"
    report(OK, f"Voice: {name}\n{change}")


def _session_port(
    report: Report,
    settings: Settings,
    session_running: Callable[[int], bool],
    free: Callable[[int], bool],
) -> bool:
    """The page of the session can be served, or is, by HomeGym itself."""
    port = settings.webview_port
    if session_running(port):
        report(OK, f"A workout is running now (port {port})")
    elif free(port):
        report(OK, f"The page of the session can open (port {port})")
    else:
        report(LOOK, first_run.session_port_taken(port))
        return False
    return True


def _editor_port(
    report: Report,
    settings: Settings,
    editor_running: Callable[[Settings], bool],
    free: Callable[[int], bool],
) -> bool:
    """The same for the editor's page, which the icon opens. False when it
    cannot be served."""
    port = settings.editor_port
    try:
        open_now = editor_running(settings)
    except edit_workouts.AnotherEditor as exc:
        report(LOOK, str(exc))
        return False
    if open_now:
        report(OK, f"The editor is open now (port {port})")
    elif free(port):
        report(OK, f"The page of the editor can open (port {port})")
    else:
        report(
            LOOK,
            f"{first_run.port_taken(port, 'the editor', 'EDITOR_PORT')}\n"
            f"Until then the HomeGym icon cannot open the editor. Start workout in\n"
            f"this folder works meanwhile.",
        )
        return False
    return True


def _make_icon() -> Path | None:
    """The icon, made or made again; the other HomeGym folder the one before
    it opened, when it did."""
    menu = start_menu.programs_folder()
    before = start_menu.folder_it_opens(menu)
    start_menu.add(menu)
    return None if before in (None, PROJECT_ROOT) else before


def _icon(report: Report, make: Callable[[], Path | None]) -> None:
    try:
        other = make()
    except start_menu.NotOurs as exc:
        report(STOP, str(exc))  # it says what to do
        return
    except Exception as exc:  # noqa: BLE001 - pywin32 has errors of its own
        report(STOP, f"The icon could not be put on the Start menu: {exc}")
        return
    if other is None:
        report(OK, "The HomeGym icon is on the Start menu")
        return
    if not other.exists():
        # This folder, most likely, before it was moved: what to run this for.
        report(
            OK,
            f"The HomeGym icon on the Start menu opens this folder now:\n"
            f"{PROJECT_ROOT}\n"
            f"Before, it was for one that is not there any more:\n"
            f"{other}",
        )
        return
    report(
        LOOK,
        f"The HomeGym icon on the Start menu was for another HomeGym folder:\n"
        f"{other}\n"
        f"Now it opens this one:\n"
        f"{PROJECT_ROOT}\n"
        f"To get the other one back, run Install HomeGym in that folder.",
    )


if __name__ == "__main__":
    sys.exit(main())
