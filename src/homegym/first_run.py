"""The first start: which file a session reads, and the user's own workout
file, made from the example.

The source: an explicit ``WORKOUTS_PATH`` always wins; an explicit
``WORKBOOK_PATH`` alone keeps the workbook, for a user who has one of their
own; otherwise a session reads ``workouts.json`` in the user's own folder,
``user/`` in the project, which Git ignores as a whole.

**The old place.** The user's files used to lie in the project root. As long
as any of them (:data:`PARTS`) is there and none is in ``user/``, the root is
where everything is read and written, as before: the program moves nothing.
With files in both places nobody can say which ones count, so a run refuses
(:func:`check_places`) and names them.

A fresh clone has no ``user/``. The first start makes it and copies
``examples/example_workouts.json`` there, so it runs at once and the user edits
working sets rather than building them from nothing. The session and the
editor both make it; a plan or a preview writes nothing.

The copy is made only for the default path and only when nothing is there. It
goes on the path in one step that fails when a file has appeared meanwhile, so
a file is never written over. A workout file named somewhere else that is
missing stays an error: it may be a Dropbox folder not synced yet, and an
example file must never land there.
"""

from __future__ import annotations

import os
from pathlib import Path

from . import store
from .settings import PROJECT_ROOT, Settings, SettingsError

WORKOUTS_NAME = "workouts.json"
LOG_NAME = "session_log.sqlite3"
SETTINGS_NAME = "settings.json"
# What SQLite leaves beside the log when a write was cut off: the log is not
# whole without it.
JOURNAL_SUFFIX = "-journal"
# The user's own files that belong together, wherever they lie. Their backups
# go with them, but a backup alone does not say where the user's files are.
PARTS = (WORKOUTS_NAME, LOG_NAME, LOG_NAME + JOURNAL_SUFFIX, SETTINGS_NAME)

EXAMPLE = PROJECT_ROOT / "examples" / "example_workouts.json"
# The workout file when WORKOUTS_PATH is not set, and the place it had before
# (the project root). Both are read at call time, never bound as a default
# argument, so the tests' guard can put them in temporary folders for every
# test.
PROJECT_WORKOUTS = PROJECT_ROOT / "user" / WORKOUTS_NAME
ROOT_WORKOUTS = PROJECT_ROOT / WORKOUTS_NAME
DEFAULT_WORKOUTS = PROJECT_WORKOUTS
OLD_WORKOUTS = ROOT_WORKOUTS
# The settings file, and the line in it that makes a session read the workout
# file when WORKBOOK_PATH is set there: WORKOUTS_PATH always wins.
SETTINGS_FILE = ".env"


class WorkoutFileMissing(FileNotFoundError):
    """A workout file named somewhere other than the default is missing."""


def parts_in(folder: Path) -> list[Path]:
    """The user's own files (:data:`PARTS`) that lie in ``folder``."""
    return [Path(folder) / name for name in PARTS if (Path(folder) / name).exists()]


def default_workouts() -> Path:
    """The workout file when WORKOUTS_PATH is not set: the one in ``user/``,
    or in the project root while the user's files are still there and none is
    in ``user/``. The file itself need not be there yet."""
    if parts_in(OLD_WORKOUTS.parent) and not parts_in(DEFAULT_WORKOUTS.parent):
        return OLD_WORKOUTS
    return DEFAULT_WORKOUTS


def _name_in(place: Path, name: str) -> str:
    """The file ``name`` in ``place`` (one of the two workout files) as a
    path in the project, the way a settings line takes it."""
    return name if place == OLD_WORKOUTS else f"user/{name}"


def default_name() -> str:
    """The default workout file as a path in the project, for a command or a
    settings line the user copies."""
    return _name_in(default_workouts(), WORKOUTS_NAME)


def workouts_line() -> str:
    """The settings line that names the default workout file: with
    WORKBOOK_PATH set it makes a session read that file instead."""
    return f"WORKOUTS_PATH={default_name()}"


def log_line() -> str:
    """The settings line that names the log beside the default workout file."""
    return f"SESSION_LOG_PATH={_name_in(default_workouts(), LOG_NAME)}"


def workbook_set(settings: Settings) -> bool:
    """Whether WORKBOOK_PATH was set: in the settings file, or by giving the
    settings another workbook than the example."""
    return (
        "WORKBOOK_PATH" in settings.env_keys
        or settings.workbook_path != Settings().workbook_path
    )


def workouts_file(settings: Settings) -> Path:
    """The workout file the editor, tidy and convert work on: WORKOUTS_PATH,
    else the default. A session may read the workbook instead
    (:func:`source`)."""
    if settings.workouts_path is not None:
        return settings.workouts_path
    return default_workouts()


def source(settings: Settings) -> Path:
    """The file a session reads: WORKOUTS_PATH when it is set, which always
    wins; else WORKBOOK_PATH when that alone is set; else the default workout
    file (:func:`default_workouts`)."""
    if settings.workouts_path is not None:
        return settings.workouts_path
    if workbook_set(settings):
        return settings.workbook_path
    return default_workouts()


def same_file(a: Path, b: Path) -> bool:
    """Whether two paths name one file, however they are written: resolved,
    and on Windows with case ignored, as the file system does."""
    return os.path.normcase(Path(a).resolve()) == os.path.normcase(Path(b).resolve())


def import_command(book: Path | None = None) -> str:
    """The import that makes the workout file from ``book``, or from a
    ``BOOK.xlsx`` the user puts in."""
    named = "BOOK.xlsx" if book is None else f'"{book}"'
    return f"uv run python -m homegym.import_xlsx {named} {default_name()}"


def is_default(path: Path) -> bool:
    """Whether ``path`` is the default workout file, however it is written."""
    return same_file(path, default_workouts())


def check_places(settings: Settings, source: Path) -> None:
    """Refuse a run on the user's own files when they lie in two places, or
    when the run names the place they are not in.

    It looks when ``source`` is ``workouts.json`` in ``user/`` or in the
    project root, by default or because it was named, or a workbook, whose
    log is kept with those files. A workout file anywhere else has its log
    and its settings beside it and is not refused, but for the one case last
    below.

    Without this a move that stops halfway would go unseen: a session would
    start a new, empty log beside the workout file and plan from no history.
    Nothing is written here, and nothing is moved or merged.

    A log SESSION_LOG_PATH names may lie in the other place on purpose, so it
    does not count as a part there. It is refused only when it is gone from
    one of the two places and there is one in the other: also for a file
    anywhere else that WORKOUTS_PATH names, since that log is then its own."""
    source = Path(source)
    here, there = DEFAULT_WORKOUTS, OLD_WORKOUTS
    workbook = source.suffix.lower() != ".json"
    log = settings.session_log_path if "SESSION_LOG_PATH" in settings.env_keys else None
    if log is not None and (workbook or same_file(source, workouts_file(settings))):
        for place, other in ((here, there), (there, here)):
            if (
                same_file(log, place.with_name(LOG_NAME))
                and not log.exists()
                and other.with_name(LOG_NAME).exists()
            ):
                raise SettingsError(
                    f"SESSION_LOG_PATH in {SETTINGS_FILE} names {log}, which is "
                    f"not there, but there is a session log at "
                    f"{other.with_name(LOG_NAME)} — change the line to "
                    f"SESSION_LOG_PATH={_name_in(other, LOG_NAME)}. Nothing was "
                    f"started or changed."
                )
    if workbook:
        if log is not None:
            return
    elif same_file(source, there):
        here, there = there, here
    elif not same_file(source, here):
        return

    def parts(place: Path) -> list[Path]:
        if log is None:
            return parts_in(place.parent)
        journal = log.with_name(log.name + JOURNAL_SUFFIX)
        return [
            part
            for part in parts_in(place.parent)
            if not (same_file(part, log) or same_file(part, journal))
        ]

    mine, others = parts(here), parts(there)
    if mine and others:
        raise SettingsError(
            f"your own files lie in two places: "
            f"{', '.join(str(p) for p in mine)} and "
            f"{', '.join(str(p) for p in others)} — put the ones you want "
            f"together in one folder, {DEFAULT_WORKOUTS.parent}, and take the "
            f"others out of the way. Nothing was started or changed."
        )
    if others and not workbook:
        # Never the default, which is in the place that holds them: the empty
        # place was named, or an editor was opened before the files moved.
        how = "start it again and name nothing, or the file in that folder"
        if settings.workouts_path is not None and same_file(
            source, settings.workouts_path
        ):
            # Change the line, never remove it: without it a WORKBOOK_PATH
            # line would send the sessions to an old workbook.
            how = (
                f"WORKOUTS_PATH in {SETTINGS_FILE} names the first: change the "
                f"line to WORKOUTS_PATH={_name_in(there, WORKOUTS_NAME)}"
            )
        raise SettingsError(
            f"{source} is not there, and your own files lie in {there.parent} "
            f"({', '.join(p.name for p in others)}) — {how}. Nothing was "
            f"started or changed."
        )


def port_taken(port: int, what: str, key: str) -> str:
    """What to say when another program has ``port``, which ``what`` needs
    and the setting ``key`` names."""
    return (
        f"Another program uses port {port}, so {what} cannot open.\n"
        f"Close that program. Or give HomeGym another port: copy "
        f"{SETTINGS_FILE}.example\n"
        f"to {SETTINGS_FILE} in this folder, unless {SETTINGS_FILE} is there "
        f"already. In {SETTINGS_FILE},\n"
        f"uncomment the line {key} and write another number there."
    )


def session_port_taken(port: int) -> str:
    """The same for the session's page, where a session with no window is
    refused: without its page nobody could stop it."""
    return (
        f"{port_taken(port, 'the page of the session', 'WEBVIEW_PORT')}\n"
        f"Start workout in the HomeGym folder works meanwhile, without the page."
    )


def make_folder(path: Path) -> None:
    """Make ``user/`` when ``path`` is the workout file in it. The folder of
    any other file is never made: it may be a Dropbox folder not synced yet."""
    if same_file(path, DEFAULT_WORKOUTS):
        Path(path).parent.mkdir(exist_ok=True)


def workbook_lines(settings: Settings) -> list[str]:
    """The startup lines for a session that reads the workbook because
    WORKBOOK_PATH alone is set: the exact line that makes it read the workout
    file instead, and how to make that file from the workbook when it is not
    there yet."""
    if settings.workouts_path is not None or not workbook_set(settings):
        return []
    lines = [
        "note: WORKBOOK_PATH is set, so this session reads the workbook, not "
        "the workout file",
        f"note: to read the workout file instead, add this line to "
        f"{SETTINGS_FILE} in the project folder: {workouts_line()}",
    ]
    if not default_workouts().exists():
        lines.append(
            f"note: make the workout file from your workbook first: "
            f"{import_command(settings.workbook_path)}"
        )
    return lines


def ensure_workout_file(
    settings: Settings,
    default: Path | None = None,
    example: Path | None = None,
) -> str | None:
    """Make the user's workout file from the example when it is the default
    path and nothing is there. Returns the line to show when it was made,
    else None: no workout file is named (``WORKOUTS_PATH`` unset), the file
    is there, or another start made it a moment before.

    Raises :class:`WorkoutFileMissing` when the file is named elsewhere and
    missing, and ``FileNotFoundError`` when the example itself is gone."""
    default = default_workouts() if default is None else default
    example = EXAMPLE if example is None else example
    path = settings.workouts_path
    if path is None:
        return None
    if path.exists():
        return None
    if not same_file(path, default):
        raise WorkoutFileMissing(
            f"workout file not found: {path} — WORKOUTS_PATH names it, so no "
            f"example is copied there; put your file there, or change the "
            f"line to {workouts_line()}"
        )
    try:
        text = Path(example).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise FileNotFoundError(
            f"the example workout file is missing: {example} — get it back "
            f"with: git checkout -- examples/{Path(example).name}"
        ) from None
    Path(path).parent.mkdir(exist_ok=True)  # user/ in a fresh clone
    try:
        store.write_atomically(path, text, absent=True)
    except store.FileChanged:
        return None  # another start made it a moment before: theirs stands
    return (
        f"Made your workout file {path} from the example; it is yours to "
        f"change with Edit workouts."
    )
