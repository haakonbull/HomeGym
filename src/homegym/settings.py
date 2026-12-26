"""Configuration: how the program behaves, not what the user trains.

Every default works on a stock Windows machine and resolves relative to the
project, never to one person's PC. `.env` in the project root overrides any
default here, so a value can change for one machine without editing tracked
code.
"""

import dataclasses
import datetime as dt
import json
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# The one piece of training content that lives here rather than in the workout
# file: the collision map describes a relation between two items, and a list
# of rows is the wrong shape for that. Pairs are symmetric; write each one
# once.
DEFAULT_COLLISIONS: dict[str, tuple[str, ...]] = {}


class SettingsError(Exception):
    """A .env override could not be applied; the message says which and why."""


@dataclass(frozen=True)
class Settings:
    workbook_path: Path = PROJECT_ROOT / "examples" / "example_workouts.xlsx"
    # The file to read: a `.json` workout file, or a `.xlsx` workbook. Unset
    # means user/workouts.json, or the workbook above when only WORKBOOK_PATH
    # is set (first_run.source).
    workouts_path: Path | None = None
    fallback_interval: dt.timedelta = dt.timedelta(minutes=5)
    default_exercise_time: dt.timedelta = dt.timedelta(seconds=60)
    stretch_markers: tuple[str, ...] = ("_no_stretching_before_this_",)
    no_stretch_markers: tuple[str, ...] = ("_x_", "_nostretch_")
    no_stretch_before_markers: tuple[str, ...] = (
        "_no_stretches_before_this_",
        "_nostretchpriorthis_",
        "_nostretchprior_",
        "_nopri_",
        "_noprior_",
        "_no_prior_",
        "_no_stretch_prior_",
        "__no_stretch_prior__",
        "_no_stretches_prior_",
        "_no_stretch_before_",
        "_no_stretches_before_",
    )
    no_stretch_after_markers: tuple[str, ...] = (
        "_no_stretches_after_this_",
        "_nostretchafterthis_",
        "_nostretchafter_",
        "_noafter_",
        "_no_after_",
        "_no_stretch_after_",
        "_no_stretches_after_",
    )
    allow_stretches_after_last_exercise: bool = True
    collisions: dict[str, tuple[str, ...]] = field(
        default_factory=lambda: dict(DEFAULT_COLLISIONS)
    )
    # None means: whatever voice the machine itself considers default, so
    # speech works on a PC with exactly one installed voice.
    voice: str | None = None
    # Words per minute. 250 is brisk but clear — announcements are short cues,
    # not prose. None would mean the engine's own (slower) default rate.
    speech_rate: int | None = 250
    # The start lock lies beside this path (session_lock), so by default it is
    # in the project root. The log itself lies beside the workout file, in
    # user/ by default: data_files.for_file puts that path here for a run.
    session_log_path: Path = PROJECT_ROOT / "session_log.sqlite3"
    webview_port: int = 8231
    # The workout editor's own loopback port, so the editor and a session can
    # be up at the same time.
    editor_port: int = 8232
    # The keys the settings file set, even to their default value, so startup
    # can tell WORKBOOK_PATH set apart from WORKBOOK_PATH left alone. It is
    # not part of what the settings are, so it plays no part in comparing them.
    env_keys: frozenset[str] = field(default=frozenset(), compare=False)


# The values ``settings.json`` beside the workout file may set
# (:mod:`.settings_json`), by field, each with the `.env` key that sets the
# same value. `.env` wins: it is the file for this one machine, kept by hand.
FILE_SETTINGS: dict[str, str] = {
    "fallback_interval": "FALLBACK_INTERVAL_SECONDS",
    "default_exercise_time": "DEFAULT_EXERCISE_TIME_SECONDS",
    "allow_stretches_after_last_exercise": "ALLOW_STRETCHES_AFTER_LAST_EXERCISE",
    "voice": "VOICE",
    "speech_rate": "SPEECH_RATE",
}


def with_file_settings(
    settings: Settings, values: dict, path: Path | None = None
) -> tuple[Settings, list[str]]:
    """``settings`` with the values of ``settings.json`` (from
    :func:`~.settings_json.read_values`) applied, and the lines for startup.

    The order is `.env`, then ``settings.json``, then the program's own
    default. A value `.env` also sets is left as `.env` has it, and one note
    names every such key. When ``settings.json`` gives a value that is used,
    one line names the file (``path``). With no values, the settings come
    back as they are and nothing is said."""
    used = {}
    overridden = []
    for field_name, value in values.items():
        key = FILE_SETTINGS[field_name]
        if key in settings.env_keys:
            overridden.append(key)
        else:
            used[field_name] = value
    notes = []
    if used and path is not None:
        notes.append(f"Settings: {path}")
    if overridden:
        names = " and ".join(overridden)
        one = len(overridden) == 1
        notes.append(
            f"note: .env {'sets' if one else 'set'} {names}, so the "
            f"{'value' if one else 'values'} of settings.json for "
            f"{'it is' if one else 'them are'} not used"
        )
    if not used:
        return settings, notes
    return dataclasses.replace(settings, **used), notes


def load_settings(env_file: Path | None = None) -> Settings:
    """Defaults, with any overrides from `.env` applied on top."""
    if env_file is None:
        env_file = PROJECT_ROOT / ".env"
    if not env_file.exists():
        return Settings()
    overrides = {}
    seen: dict[str, int] = {}
    for key, value, lineno in _env_lines(env_file):
        where = f"{env_file.name}, line {lineno}"
        # A key set twice is almost always a mistake, and the later line would
        # win in silence. Name both lines so the user can delete one.
        if key in seen:
            raise SettingsError(
                f"{where}: {key} is set more than once — also on line "
                f"{seen[key]}; keep only one"
            )
        seen[key] = lineno
        if key not in _PARSERS:
            raise SettingsError(
                f"{where}: unknown key {key!r} — valid keys are {', '.join(sorted(_PARSERS))}"
            )
        if not value:
            raise SettingsError(
                f"{where}: {key} has no value — set one, or delete the line"
            )
        try:
            field_name, parsed = _PARSERS[key](value)
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            raise SettingsError(f"{where}: could not read {key}: {exc}") from exc
        overrides[field_name] = parsed
    settings = Settings(**overrides, env_keys=frozenset(seen))
    if settings.editor_port == settings.webview_port:
        # The editor binds its port alone, so on the session view's port it
        # would keep the session view from coming up.
        raise SettingsError(
            f"{env_file.name}: EDITOR_PORT and WEBVIEW_PORT are both "
            f"{settings.editor_port} — the editor and the session view need "
            f"a port each"
        )
    return settings


def _env_text(env_file: Path) -> str:
    """The text of the settings file. Notepad may have put a byte-order mark
    first, which is read past; any other encoding than UTF-8 is refused."""
    data = env_file.read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = None
    # UTF-16 without a mark of its own decodes, with a zero after each letter.
    if text is None or "\0" in text:
        raise SettingsError(
            f"{env_file} is not saved as UTF-8 — open it in Notepad, choose "
            f"File and Save as, pick UTF-8 under Encoding, and save it over the "
            f"old one"
        )
    return text


def _env_lines(env_file: Path):
    for lineno, raw in enumerate(_env_text(env_file).splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise SettingsError(
                f"{env_file.name}, line {lineno}: expected KEY=VALUE, got {line!r}"
            )
        key, _, value = line.partition("=")
        yield key.strip(), _unquote(value.strip()), lineno


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _path(value: str) -> Path:
    p = Path(value)
    return p if p.is_absolute() else PROJECT_ROOT / p


def _positive_seconds(value: str) -> dt.timedelta:
    seconds = int(value)
    if seconds <= 0:
        raise ValueError(f"must be a positive number of seconds, got {seconds}")
    return dt.timedelta(seconds=seconds)


def _markers(value: str) -> tuple[str, ...]:
    markers = tuple(m.strip() for m in value.split(",") if m.strip())
    if not markers:
        raise ValueError("expected a comma-separated list of markers")
    return markers


def _collisions(value: str) -> dict[str, tuple[str, ...]]:
    parsed = json.loads(value)
    if not isinstance(parsed, dict):
        raise ValueError('expected a JSON object like {"deadlift": ["back stretch"]}')
    result = {}
    for name, others in parsed.items():
        if not isinstance(others, list) or not all(isinstance(o, str) for o in others):
            raise ValueError(f"{name!r} must map to a list of names")
        result[name] = tuple(others)
    return result


def _port(value: str) -> int:
    port = int(value)
    if not 1 <= port <= 65535:
        raise ValueError(f"not a port number: {port}")
    return port


def _positive_int(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise ValueError(f"must be positive, got {number}")
    return number


def _bool(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError("expected true/false, yes/no, on/off, or 1/0")


_PARSERS = {
    "WORKBOOK_PATH": lambda v: ("workbook_path", _path(v)),
    "WORKOUTS_PATH": lambda v: ("workouts_path", _path(v)),
    "FALLBACK_INTERVAL_SECONDS": lambda v: ("fallback_interval", _positive_seconds(v)),
    "DEFAULT_EXERCISE_TIME_SECONDS": lambda v: (
        "default_exercise_time",
        _positive_seconds(v),
    ),
    "STRETCH_MARKERS": lambda v: ("stretch_markers", _markers(v)),
    "NO_STRETCH_MARKERS": lambda v: ("no_stretch_markers", _markers(v)),
    "NO_STRETCH_BEFORE_MARKERS": lambda v: (
        "no_stretch_before_markers",
        _markers(v),
    ),
    "NO_STRETCH_AFTER_MARKERS": lambda v: (
        "no_stretch_after_markers",
        _markers(v),
    ),
    "ALLOW_STRETCHES_AFTER_LAST_EXERCISE": lambda v: (
        "allow_stretches_after_last_exercise",
        _bool(v),
    ),
    "COLLISIONS": lambda v: ("collisions", _collisions(v)),
    "VOICE": lambda v: ("voice", v),
    "SPEECH_RATE": lambda v: ("speech_rate", _positive_int(v)),
    "SESSION_LOG_PATH": lambda v: ("session_log_path", _path(v)),
    "WEBVIEW_PORT": lambda v: ("webview_port", _port(v)),
    "EDITOR_PORT": lambda v: ("editor_port", _port(v)),
}
