"""Where a workout file keeps its session log and its settings: beside it,
by its name.

- A file named ``workouts.json`` keeps the names it always had:
  ``session_log.sqlite3`` and ``settings.json`` in its own folder. The user's
  own files so lie together in ``user/``, and a ``workouts.json`` still in the
  project root has, byte for byte, the log and the settings it had before
  (:mod:`.first_run` says which of the two places holds).
- Any other workout file ``X.json`` has ``X.session_log.sqlite3`` and
  ``X.settings.json`` beside it. A test file in the project folder, or the
  example in ``examples/``, so never shares the user's log or settings.
- A workbook has no settings file, and a session on one keeps the machine's
  log: ``SESSION_LOG_PATH``, else the one beside the default workout file.
- ``SESSION_LOG_PATH``, when it is set, is the log of the machine's own file
  only: the one ``WORKOUTS_PATH`` names, else the default ``workouts.json``.
- With the user's files in two places, :func:`for_file` refuses
  (:func:`.first_run.check_places`).

Every reader and writer of the log takes its path from :func:`for_file`: a
session (its plan, its record and its view's history), the editor (N and the
unit switch), the import and the schema 4 conversion.

The start lock stays one per machine (:func:`lock_log`, :mod:`.session_lock`),
in the project root whatever file a session reads and wherever the user's
files lie, or beside a log ``SESSION_LOG_PATH`` names in some other folder. It
is taken before ``user/`` is made, and a session started before the files were
moved meets one started after on the same lock.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

from . import first_run
from .first_run import LOG_NAME, SETTINGS_NAME, WORKOUTS_NAME
from .settings import Settings

# A settings file is never a workout file with settings of its own.
_SETTINGS_SUFFIX = "." + SETTINGS_NAME


def _beside(source: Path, name: str) -> Path:
    source = Path(source)
    if source.name.lower() == WORKOUTS_NAME:
        return source.with_name(name)
    return source.with_name(f"{source.stem}.{name}")


def log_file(source: Path) -> Path:
    """The session log beside the workout file ``source``, by its name."""
    return _beside(source, LOG_NAME)


def settings_file(source: Path) -> Path | None:
    """The settings file beside the workout file ``source``, by its name.
    None for a workbook, which has none, and for a file that is itself a
    settings file."""
    source = Path(source)
    name = source.name.lower()
    if (
        source.suffix.lower() != ".json"
        or name == SETTINGS_NAME
        or name.endswith(_SETTINGS_SUFFIX)
    ):
        return None
    return _beside(source, SETTINGS_NAME)


def log_set(settings: Settings) -> bool:
    """Whether the session log was named: by SESSION_LOG_PATH in the
    settings file, or by giving the settings another log than the default."""
    return (
        "SESSION_LOG_PATH" in settings.env_keys
        or settings.session_log_path != Settings().session_log_path
    )


def lock_log(settings: Settings) -> Path:
    """The path the start lock lies beside: the one in the project root for
    any log in the root or in ``user/``, also one SESSION_LOG_PATH names;
    a log anywhere else keeps the lock beside itself."""
    log = settings.session_log_path
    for place in (first_run.DEFAULT_WORKOUTS, first_run.OLD_WORKOUTS):
        if first_run.same_file(log.parent, place.parent):
            return Settings().session_log_path
    return log


def _own_and_default_log(settings: Settings, source: Path) -> tuple[Path, Path] | None:
    """The log of ``source`` and the one beside the default workout file,
    when WORKOUTS_PATH names ``source``, it lies somewhere else, no log is
    named, and the default's log is there. Until logs lay beside the workout
    file, such a file shared the default's. None in every other case, so for
    a file opened with --path too."""
    source = Path(source)
    if (
        source.suffix.lower() != ".json"
        or settings.workouts_path is None
        or not first_run.same_file(source, settings.workouts_path)
        or log_set(settings)
        or any(
            first_run.same_file(source, place)
            for place in (first_run.DEFAULT_WORKOUTS, first_run.OLD_WORKOUTS)
        )
    ):
        return None
    default = log_file(first_run.default_workouts())
    return (log_file(source), default) if default.exists() else None


def log_note(settings: Settings, source: Path) -> str | None:
    """What to say when a run on ``source`` starts with no history while
    another log holds it (:func:`_own_and_default_log`). None once the file
    has a log of its own. Nothing is refused: a workout file of its own has a
    log of its own.

    ``settings`` are the ones read, before :func:`for_file`."""
    logs = _own_and_default_log(settings, source)
    if logs is None or logs[0].exists():
        return None
    own, default = logs
    return (
        f"no training history is read: the log of this workout file is {own}, "
        f"which is not there yet, and the log at {default} is not used for it. "
        f"To keep that history, add this line to {first_run.SETTINGS_FILE} in "
        f"the project folder: {first_run.log_line()}"
    )


def two_logs_note(settings: Settings, source: Path) -> str | None:
    """:func:`log_note`, and for as long as both logs are there a line that
    says which one counts: the first session makes the file's own log, and
    the history from before would then be left out without a word. For the
    editor, which shows it beside how often you train."""
    note = log_note(settings, source)
    logs = _own_and_default_log(settings, source)
    if note is not None or logs is None:
        return note
    own, default = logs
    return (
        f"only the log of this workout file, {own}, is counted; there is "
        f"another at {default}. To use that one instead, add this line to "
        f"{first_run.SETTINGS_FILE} in the project folder: {first_run.log_line()}"
    )


def session_log_for(settings: Settings, source: Path) -> Path:
    """The session log of a run on ``source``: the named log for the
    machine's own file and for a workbook, else the log beside the file (for
    a workbook, the one beside the default workout file)."""
    source = Path(source)
    if source.suffix.lower() != ".json":
        if log_set(settings):
            return settings.session_log_path
        return log_file(first_run.default_workouts())
    if log_set(settings) and first_run.same_file(
        source, first_run.workouts_file(settings)
    ):
        return settings.session_log_path
    return log_file(source)


def for_file(settings: Settings, source: Path) -> Settings:
    """``settings`` with the session log of a run on ``source``. Raises
    :class:`~.settings.SettingsError` when the user's own files lie in two
    places, so no run reads or starts the wrong log."""
    first_run.check_places(settings, source)
    log = session_log_for(settings, source)
    if log == settings.session_log_path:
        return settings
    return dataclasses.replace(settings, session_log_path=log)
