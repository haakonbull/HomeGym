"""``settings.json``: the five settings the editor can change, in a file of
their own beside the workout file.

The file is found from the workout file's path (:func:`beside`), so there is
no setting for where it is: ``settings.json`` beside a file named
``workouts.json``, and ``X.settings.json`` beside any other ``X.json``
(:mod:`.data_files`). It holds one JSON object with any of
``fallback_interval`` and ``default_exercise_time`` (durations above zero),
``allow_stretches_after_last_exercise`` (true or false), ``voice`` (a name)
and ``speech_rate`` (a whole number above zero, words a minute). A value that
is left out, and a file that is not there, mean the next in line: `.env` on
this machine first, then this file, then the program's own default
(:func:`~.settings.with_file_settings`).

Nothing here writes the file when nobody asked: a missing file is read as no
values. The editor writes it (:mod:`.edit`), the way it writes the workout
file: atomically, with a backup, and never over bytes it did not read. A file
that cannot be read is an error that names the file and the field.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from . import data_files
from .content import MalformedWorkbookError, is_blank, shown
from .store import _check_object, _duration, _flag, loads

NAME = "settings.json"

# Each is a field of :class:`~.settings.Settings` by the same name, in the
# order the file is written.
KEYS = (
    "fallback_interval",
    "default_exercise_time",
    "allow_stretches_after_last_exercise",
    "voice",
    "speech_rate",
)


def beside(source: Path) -> Path | None:
    """Where the settings of the workout file ``source`` are kept: in the
    same folder, by its name (:func:`.data_files.settings_file`). None for a
    workbook, which has no such file, and for a settings file itself."""
    return data_files.settings_file(Path(source))


def parse(data: bytes, name: str) -> dict:
    """The bytes of a settings file as the object written in it, with its
    values unchecked (:func:`check` does that). ``name`` is how an error
    names the file."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise MalformedWorkbookError(
            f"{name}: not UTF-8 text (byte {exc.start}) — save the settings "
            f"file as UTF-8"
        ) from exc
    written = loads(text, name)
    if not isinstance(written, dict):
        raise MalformedWorkbookError(
            f"{name}: expected an object, got {type(written).__name__}"
        )
    return written


def check(written, where: str = "settings") -> dict:
    """The written settings checked, as :class:`~.settings.Settings` field
    names with their values. ``where`` is the place an error names: the file,
    or «settings» for what a page sent."""
    _check_object(written, where, KEYS)
    values: dict = {}
    for key in ("fallback_interval", "default_exercise_time"):
        if key in written:
            place = f"{where}, {key}"
            duration = _duration(written[key], place)
            if not isinstance(duration, dt.timedelta):
                raise MalformedWorkbookError(
                    f"{place}: expected a time like 5:00, got {shown(written[key])}"
                )
            if duration <= dt.timedelta(0):
                raise MalformedWorkbookError(
                    f"{place}: must be above zero, got {shown(written[key])}"
                )
            values[key] = duration
    if "allow_stretches_after_last_exercise" in written:
        values["allow_stretches_after_last_exercise"] = _flag(
            written, "allow_stretches_after_last_exercise", where
        )
    if "voice" in written:
        voice = written["voice"]
        if not isinstance(voice, str) or is_blank(voice):
            raise MalformedWorkbookError(
                f"{where}, voice: expected the name of a voice, got "
                f"{shown(voice)} — leave the field out for the PC's own voice"
            )
        values["voice"] = voice.strip()
    if "speech_rate" in written:
        rate = written["speech_rate"]
        if type(rate) is not int or rate <= 0:
            raise MalformedWorkbookError(
                f"{where}, speech_rate: expected a whole number above zero "
                f"(words a minute), got {shown(rate)}"
            )
        values["speech_rate"] = rate
    return values


def read_values(path: Path | None) -> dict:
    """The checked values of the settings file at ``path``; none when there
    is no such file, or no path. Nothing is written. A file that is there
    and cannot be opened is an error that names it."""
    if path is None:
        return {}
    try:
        data = Path(path).read_bytes()
    except FileNotFoundError:
        return {}
    except OSError as exc:
        # A folder by that name, or no permission: an error a start can show,
        # not a crash.
        raise MalformedWorkbookError(
            f"{path}: cannot be read — {exc.strerror or exc}"
        ) from exc
    return check(parse(data, str(path)), str(path))


def dumps(written: dict) -> str:
    """The text of a settings file: indented, æøå as they are, the keys in
    one fixed order."""
    ordered = {key: written[key] for key in KEYS if key in written}
    return json.dumps(ordered, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
