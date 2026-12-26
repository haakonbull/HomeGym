"""Reads and writes the workout file: one JSON document, schema 4.

The workout file holds the exercise sets, the stretch sets and the pools — the
default values of every exercise and every stretch — as ordered lists, plus
*tonight*: the exercise set, the stretch set and the stretch scale of the next
run. Tonight's choice is what you last picked and stays until you pick again; a
combination is not stored under a name of its own. This module checks the
file's *shape* — which keys exist, that names are text, that every list is a
list — and hands it to :func:`~.content.build_content` as a
:class:`~.content.RawContent`, so what the values mean is judged by exactly the
same code as for a workbook.

``stretch_unit`` is ``"week"`` (the default, by leaving it out) or
``"session"``: in a session file a stretch set row carries ``probability``, a
chance in each session with no history, in place of ``frequency``
(:mod:`.stretch_unit` switches it).

A field that is absent is the same as an empty cell: the name's default, then
the global fallback. A row in a stretch set carries a weekly ``frequency`` —
about how many times a week the stretch should come — and no probability.
The merge draws it by the frequency and the sessions a week the log shows,
and holds it back once it came often enough (weekly frequency). An absent
frequency means every session, with no cap; 0 means never. It has no
default in the pool. ``null``
is refused, so there is one way to say "empty". Durations are written
``m:ss`` or ``h:mm:ss``; a whole number of seconds is accepted too.
``"no_stretch_after": true`` on an exercise set row leaves the rest period
after that row free of stretches, every ``&&`` part of the row included; the
field is left out when it is false. Stretch markers in names are not read in
this file: the tick is the only way to mark a row.
``tonight.stretch_scale`` (a number from 0, 1 when absent) multiplies the
chance of every row of tonight's stretch set, a row with no frequency too.
With the stretch set ``none`` it does nothing, and it is kept until the next
pick.

A schema 1, 2 or 3 file is refused: schema 1 and 2 with a hint to import
the workbook again, schema 3 with the one-time convert command first
(:mod:`.convert_schema4`) and the import second. Schema 2 had a default probability
in the stretch pool, and schema 3 a probability on each stretch set row.

Errors name the place as ``exercise set 'X', row N`` or ``stretch set 'X',
row N``, counting rows from 1.
"""

import dataclasses
import datetime as dt
import glob
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

from .content import (
    MalformedWorkbookError,
    RawBlock,
    RawCell,
    RawContent,
    RawLookup,
    RawRow,
    WorkbookContent,
    build_content,
    finite_number,
    is_blank,
    normalize_name,
    shown,
)

SCHEMA = 4

# The keys of each object, in the order they are written.
_DOCUMENT_KEYS = (
    "schema",
    "stretch_unit",
    "tonight",
    "pools",
    "exercise_sets",
    "stretch_sets",
)

# The unit of a stretch set row's number: about how many times a week
# (``frequency``), or a chance in each session (``probability``, no history).
# Absent is "week", so a file written before the field existed reads as it did.
WEEK = "week"
SESSION = "session"
UNITS = (WEEK, SESSION)
# The key a stretch set row carries its number under, per unit.
UNIT_KEYS = {WEEK: "frequency", SESSION: "probability"}
_TONIGHT_KEYS = ("exercise_set", "stretch_set", "stretch_scale")
_POOLS_KEYS = ("exercises", "stretches")
_BLOCK_KEYS = ("name", "rows")
_EXERCISE_ROW_KEYS = ("name", "time", "no_stretch_after")
_STRETCH_ROW_KEYS = ("name", "time", "frequency", "effort")
_SESSION_ROW_KEYS = ("name", "time", "probability", "effort")
# The order a stretch set row's keys are written in, either unit.
_STRETCH_ROW_ORDER = ("name", "time", "frequency", "probability", "effort")
_EXERCISE_DEFAULT_KEYS = ("name", "time", "exercise_time")
# The stretch pool holds no frequency: that stands on the row in a set.
_STRETCH_DEFAULT_KEYS = ("name", "time", "effort")

# Commands that work as written: both take the usual workout file by themselves.
_IMPORT_COMMAND = (
    "import the workbook again, in PowerShell in the HomeGym folder, with the "
    "path of your workbook for BOOK.xlsx (in quotes when it has a space): "
    "uv run python -m homegym.import_xlsx BOOK.xlsx --overwrite (it writes your "
    "usual workout file; for another one, put that file's path after the workbook's)"
)

_IMPORT_AGAIN = (
    "nothing is lost, the workouts are in the workbook. To get a schema "
    f"{SCHEMA} file, {_IMPORT_COMMAND}"
)

# What to do with a schema 3 file: convert it once, or import again.
_SCHEMA_3_NEXT = (
    f"convert it once to schema {SCHEMA}, which keeps the old file as "
    "FILE.schema3.bak. In PowerShell in the HomeGym folder: "
    "uv run python -m homegym.convert_schema4 (it converts your usual "
    "workout file; for another one, put that file's path after it, in quotes when "
    f"it has a space) — or {_IMPORT_COMMAND}"
)

# Older forms this reader has no path for.
_OLD_SCHEMAS = (1, 2)

# Keys in the file whose values are durations.
_DURATION_KEYS = ("time", "exercise_time")
# Keys that are a tick on the row rather than a field of the content.
_FLAG_KEYS = ("no_stretch_after",)

_M_SS = re.compile(r"(\d+):([0-5]\d)")
_H_MM_SS = re.compile(r"(\d+):([0-5]\d):([0-5]\d)")


def read_workouts(path: Path) -> WorkbookContent:
    """The workout file's content, with every value checked."""
    return build_content(read_raw_workouts(path))


def read_raw_workouts(path: Path) -> RawContent:
    """The workout file's blocks and rows as they stand, shape checked, with
    tonight's stretch set scaled."""
    return raw_content(read_document(path))


def read_document(path: Path):
    """The workout file parsed, before its shape is checked."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"workout file not found: {path}")
    try:
        # utf-8-sig: a byte-order mark, as some editors write one, is read
        # past rather than refused.
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise MalformedWorkbookError(
            f"{path}: not UTF-8 text (byte {exc.start}) — save the workout "
            f"file as UTF-8. {way_back(path)}"
        ) from exc
    except OSError as exc:
        raise MalformedWorkbookError(
            f"{path}: cannot be read — {exc.strerror or exc}"
        ) from exc
    return loads_file(text, path)


def loads_file(text: str, path: Path):
    """:func:`loads` for the text of the file at ``path``. A file that is
    broken is named with its folder, and with the way back to a whole one."""
    try:
        return loads(text, path.name)
    except MalformedWorkbookError as exc:
        # Only a fault in the JSON itself comes with a line and a column.
        mend = (
            "That line and column are often enough to mend the file in Notepad. "
            if isinstance(exc.__cause__, json.JSONDecodeError) and text.strip()
            else ""
        )
        raise MalformedWorkbookError(
            f"{exc}. The file is in {path.parent}. {mend}{way_back(path)}"
        ) from exc


def _backup_order(name: str) -> tuple[str, int]:
    """Where a backup's name stands in time: its stamp, then the number a
    second one from the same second got (:func:`_backup`), as a number."""
    stamp, number = re.search(
        r"\.backup-(\d{8}-\d{6})?.*?(?:-(\d+))?\.json$", name, re.I
    ).groups()
    return stamp or "", int(number or 1)


def way_back(path: Path) -> str:
    """How to get back to the newest backup of a workout file that cannot be
    read, and what that loses: a backup is the file as it was *before* a save."""
    try:
        backups = list(path.parent.glob(f"{glob.escape(path.stem)}.backup-*.json"))
        # By name, which holds the time: a copy may have got a new date.
        newest = max((b.name for b in backups), key=_backup_order, default=None)
    except OSError:
        newest = None
    if newest is None:
        nothing = "There is no backup of it in that folder."
        # Here and not at the top: first_run needs this module.
        from .first_run import is_default

        if not is_default(path):
            return nothing  # only the default file is made from the example
        return (
            f"{nothing} If you cannot mend it, give it another name, such as "
            f"{path.stem}-broken{path.suffix}: the next start then makes a new "
            f"{path.name} from the example (not if WORKBOOK_PATH is set: your "
            f"sessions then read that workbook). What you had is only in the file "
            f"you renamed."
        )
    return (
        f"To get back to the last backup, rename the broken file and give a copy "
        f"of {newest}, in the same folder, the name {path.name}. That backup is "
        f"the file as it was before the last save, so what that save changed is "
        f"not in it"
    )


def loads(text: str, name: str = "the workout file"):
    """Parse the text strictly: plain JSON numbers only (no ``NaN`` or
    ``Infinity``), and every key at most once in an object — Python's
    parser would otherwise let the last of two equal keys win in silence."""

    def no_constant(constant: str):
        raise MalformedWorkbookError(
            f"{name}: {constant} is not a number a workout file may hold"
        )

    def unique_keys(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                named = dict(pairs).get("name")
                where = f" in the object named {named!r}" if named else ""
                raise MalformedWorkbookError(
                    f"{name}: the field {key!r} appears twice{where} — keep one"
                )
            obj[key] = value
        return obj

    try:
        return json.loads(
            text, parse_constant=no_constant, object_pairs_hook=unique_keys
        )
    except json.JSONDecodeError as exc:
        raise MalformedWorkbookError(
            f"{name}, line {exc.lineno}, column {exc.colno}: not valid "
            f"JSON — {exc.msg}"
        ) from exc
    except (ValueError, RecursionError) as exc:
        # Python refuses an integer of more than 4300 digits, and nesting
        # deeper than its stack, with errors that are not JSONDecodeError.
        raise MalformedWorkbookError(
            f"{name}: cannot be read as a workout file — {str(exc)[:120]}"
        ) from exc


def raw_content(document) -> RawContent:
    """The raw model of a parsed workout file, with tonight's stretch set
    scaled by tonight's stretch scale."""
    return with_stretch_scale(*raw_sets(document))


def raw_sets(document) -> tuple[RawContent, float]:
    """The raw model of a parsed workout file with every stretch set as it
    is written, and tonight's stretch scale apart from it."""
    if not isinstance(document, dict):
        _check_object(document, "the workout file", _DOCUMENT_KEYS)
    schema = document.get("schema")
    if type(schema) is int and schema in _OLD_SCHEMAS:
        raise MalformedWorkbookError(
            f"the workout file: schema {schema} is an old form, and this program "
            f"reads schema {SCHEMA} — {_IMPORT_AGAIN}"
        )
    if type(schema) is int and schema == 3:
        raise MalformedWorkbookError(
            f"the workout file: schema 3 is an old form (a probability on each "
            f"stretch set row), and this program reads schema {SCHEMA} (a "
            f"frequency a week) — {_SCHEMA_3_NEXT}"
        )
    if type(schema) is not int or schema != SCHEMA:
        raise MalformedWorkbookError(
            f"the workout file: 'schema' must be {SCHEMA}, got {schema!r}"
        )
    _check_object(document, "the workout file", _DOCUMENT_KEYS)

    unit = stretch_unit(document)
    tonight = _required(document, "tonight", "the workout file")
    _check_object(tonight, "tonight", _TONIGHT_KEYS)
    exercise_pointer = _pointer(tonight, "exercise_set")
    stretch_pointer = _pointer(tonight, "stretch_set")
    scale = _stretch_scale(tonight)

    pools = document.get("pools", {})
    _check_object(pools, "pools", _POOLS_KEYS)
    exercise_defaults = _lookup(
        pools.get("exercises", []), "exercise pool", _EXERCISE_DEFAULT_KEYS
    )
    stretch_defaults = _lookup(
        pools.get("stretches", []), "stretch pool", _STRETCH_DEFAULT_KEYS
    )

    exercise_sets = _blocks(
        document, "exercise_sets", "exercise set", _EXERCISE_ROW_KEYS
    )
    stretch_sets = _blocks(
        document,
        "stretch_sets",
        "stretch set",
        _STRETCH_ROW_KEYS if unit == WEEK else _SESSION_ROW_KEYS,
        frequency_rows=unit == WEEK,
        unit=unit,
    )

    raw = RawContent(
        workouts=exercise_sets,
        exercise_defaults=(exercise_defaults,),
        stretch_defaults=stretch_defaults,
        stretch_blocks=stretch_sets,
        workout_pointer=exercise_pointer,
        stretch_pointer=stretch_pointer,
        workout_pointer_where="tonight, exercise_set",
        stretch_pointer_where="tonight, stretch_set",
        stretch_defaults_place="the stretch pool",
        reads_markers=False,
    )
    return raw, scale


def with_stretch_scale(raw: RawContent, scale: float) -> RawContent:
    """The content with the stretch set tonight names scaled
    (``RawBlock.probability_scale``): the chance of every row is multiplied
    by ``scale``. With ``none``, or a name no set has,
    nothing changes; the miss is reported when the set is selected."""
    wanted = normalize_name(raw.stretch_pointer)
    return dataclasses.replace(
        raw,
        stretch_blocks=tuple(
            (
                dataclasses.replace(block, probability_scale=scale)
                if normalize_name(block.heading) == wanted
                else block
            )
            for block in raw.stretch_blocks
        ),
    )


def parse_duration(value):
    """A duration written in the file, as ``timedelta``: ``m:ss``,
    ``h:mm:ss`` or a whole number of seconds. Anything else is returned
    untouched, so the check in :func:`~.content.as_duration` reports it as
    it is written."""
    if isinstance(value, int) and not isinstance(value, bool):
        return dt.timedelta(seconds=value)
    if isinstance(value, str):
        text = value.strip()
        match = _H_MM_SS.fullmatch(text)
        if match:
            hours, minutes, seconds = (int(part) for part in match.groups())
            return dt.timedelta(hours=hours, minutes=minutes, seconds=seconds)
        match = _M_SS.fullmatch(text)
        if match:
            minutes, seconds = (int(part) for part in match.groups())
            return dt.timedelta(minutes=minutes, seconds=seconds)
    return value


def _duration(value, where: str):
    try:
        return parse_duration(value)
    except (OverflowError, ValueError) as exc:
        raise MalformedWorkbookError(
            f"{where}: {shown(value)} is too long to be a duration"
        ) from exc


def format_duration(duration: dt.timedelta) -> str:
    """How a duration is written in the file: ``m:ss`` below an hour,
    ``h:mm:ss`` from an hour up."""
    if duration < dt.timedelta(0) or duration % dt.timedelta(seconds=1):
        raise ValueError(f"not a whole, non-negative number of seconds: {duration}")
    total = int(duration.total_seconds())
    hours, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def dumps(document: dict) -> str:
    """The text of a workout file: indented, æøå as they are, and every
    object's keys in one fixed order, so the same content always gives the
    same bytes and a diff shows only what changed. A number that is not
    finite raises ValueError: the file could not be read back."""
    return (
        json.dumps(_ordered(document), indent=2, ensure_ascii=False, allow_nan=False)
        + "\n"
    )


def _ordered(document: dict) -> dict:
    """The document with every object's keys in the order they are written."""
    ordered = _keys(document, _DOCUMENT_KEYS)
    if "tonight" in ordered:
        ordered["tonight"] = _keys(ordered["tonight"], _TONIGHT_KEYS)
    if "pools" in ordered:
        pools = _keys(ordered["pools"], _POOLS_KEYS)
        if "exercises" in pools:
            pools["exercises"] = [
                _keys(row, _EXERCISE_DEFAULT_KEYS) for row in pools["exercises"]
            ]
        if "stretches" in pools:
            pools["stretches"] = [
                _keys(row, _STRETCH_DEFAULT_KEYS) for row in pools["stretches"]
            ]
        ordered["pools"] = pools
    for key, row_keys in (
        ("exercise_sets", _EXERCISE_ROW_KEYS),
        ("stretch_sets", _STRETCH_ROW_ORDER),
    ):
        if key in ordered:
            ordered[key] = [_ordered_block(block, row_keys) for block in ordered[key]]
    return ordered


def _ordered_block(block: dict, row_keys: tuple[str, ...]) -> dict:
    ordered = _keys(block, _BLOCK_KEYS)
    if "rows" in ordered:
        ordered["rows"] = [_keys(row, row_keys) for row in ordered["rows"]]
    return ordered


def _keys(obj: dict, order: tuple[str, ...]) -> dict:
    """The object with the known keys first, in their order, then any other
    key sorted."""
    known = [key for key in order if key in obj]
    rest = sorted(key for key in obj if key not in order)
    return {key: obj[key] for key in known + rest}


# --- Writing the file ---------------------------------------------------------


class FileChanged(Exception):
    """The file no longer holds the bytes a write was checked against."""

    def __init__(self, path: Path, current: bytes | None):
        super().__init__(f"{path} changed since it was read")
        self.current = current  # None when the file is gone


def write_atomically(
    path: Path, text: str, expected: bytes | None = None, absent: bool = False
) -> Path | None:
    """Write ``text`` to ``path`` so that a whole file is on the path at
    every moment: the new text goes to a temporary file first, the old file
    is copied to a backup that never overwrites another, and only then does
    the new file replace the old in one step. When anything fails on the
    way, the old file is still there, untouched. Returns the backup, or None
    when there was no old file.

    With ``expected``, the old file must still hold exactly those bytes
    right before the replace, and the backup is written from them, so the
    backup is the file the caller checked; otherwise :class:`FileChanged`
    is raised and nothing is written.

    With ``absent``, there must be no file on the path: the new file is put
    there in a step that fails when one has appeared, also at the last
    moment, and :class:`FileChanged` is raised with that file untouched."""
    path = Path(path)
    if absent and expected is not None:
        raise ValueError("a file cannot both be absent and hold expected bytes")
    temporary = write_temporary(path, text)
    try:
        if absent:
            _place_new(temporary, path)
            return None
        if expected is not None:
            try:
                current = path.read_bytes()
            except FileNotFoundError:
                current = None
            if current != expected:
                raise FileChanged(path, current)
            backup = _backup(path, expected)
        else:
            backup = _backup(path) if path.exists() else None
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return backup


def _place_new(temporary: Path, path: Path) -> None:
    """``temporary`` on ``path``, only when nothing is there: a rename on
    Windows, which refuses an existing target, and elsewhere a hard link,
    which does too. Either is one step, so no file is ever replaced."""
    try:
        if os.name == "nt":
            os.rename(temporary, path)
        else:
            os.link(temporary, path)
    except FileExistsError:
        try:
            current = path.read_bytes()
        except OSError:
            current = None
        raise FileChanged(path, current) from None


def write_temporary(path: Path, text: str) -> Path:
    """The text in a new file next to ``path``, flushed to disk."""
    handle = tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        newline="\n",
        dir=path.parent,
        prefix=f"{path.name}.",
        suffix=".tmp",
        delete=False,
    )
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return temporary


def _stamp() -> str:
    return dt.datetime.now().strftime("%Y%m%d-%H%M%S")


def _backup(path: Path, data: bytes | None = None) -> Path:
    """A copy of ``path`` — or ``data`` in its place — under a name no other
    file has: opened with exclusive create, so an existing backup is never
    overwritten, also when two imports run in the same second."""
    stamp = _stamp()
    for n in range(1, 1000):
        suffix = "" if n == 1 else f"-{n}"
        backup = path.with_name(f"{path.stem}.backup-{stamp}{suffix}{path.suffix}")
        try:
            target = open(backup, "xb")
        except FileExistsError:
            continue
        try:
            with target:
                if data is None:
                    with open(path, "rb") as source:
                        shutil.copyfileobj(source, target)
                else:
                    target.write(data)
                target.flush()
                os.fsync(target.fileno())
        except BaseException:
            backup.unlink(missing_ok=True)  # never leave half a backup
            raise
        return backup
    raise FileExistsError(f"no free backup name for {path} at {stamp}")


# --- Shape checks -------------------------------------------------------------


def stretch_unit(document) -> str:
    """The unit of the stretch set rows' numbers: ``"week"`` when the file
    does not say, else what it says, which must be one of :data:`UNITS`."""
    unit = document.get("stretch_unit", WEEK) if isinstance(document, dict) else WEEK
    if not isinstance(unit, str) or unit not in UNITS:
        raise MalformedWorkbookError(
            f"the workout file: 'stretch_unit' must be "
            f"{' or '.join(repr(u) for u in UNITS)}, got {unit!r}"
        )
    return unit


def _check_object(value, where: str, allowed: tuple[str, ...]) -> None:
    if not isinstance(value, dict):
        raise MalformedWorkbookError(
            f"{where}: expected an object, got {type(value).__name__}"
        )
    for key, item in value.items():
        if key not in allowed:
            raise MalformedWorkbookError(
                f"{where}: unknown field {key!r} — expected "
                f"{', '.join(repr(k) for k in allowed)}"
            )
        if item is None:
            raise MalformedWorkbookError(
                f"{where}: {key!r} is null — leave the field out instead"
            )


def _required(obj: dict, key: str, where: str):
    if key not in obj:
        raise MalformedWorkbookError(f"{where}: {key!r} is missing")
    return obj[key]


def _list(value, where: str) -> list:
    if not isinstance(value, list):
        raise MalformedWorkbookError(
            f"{where}: expected a list, got {type(value).__name__}"
        )
    return value


def _text(value, where: str) -> str:
    if not isinstance(value, str) or is_blank(value):
        raise MalformedWorkbookError(f"{where}: expected a name, got {value!r}")
    return value.strip()


def _pointer(tonight: dict, key: str) -> str:
    """A missing choice cannot be told apart from one you meant to fill in,
    so it fails here rather than silently changing the session."""
    where = f"tonight, {key}"
    if key not in tonight:
        raise MalformedWorkbookError(f"{where}: the choice is missing")
    return _text(tonight[key], where)


def _stretch_scale(tonight: dict) -> float:
    """Tonight's stretch scale: 1 when the field is absent, else a finite
    number from 0."""
    if "stretch_scale" not in tonight:
        return 1.0
    written = tonight["stretch_scale"]
    scale = finite_number(written)
    if scale is None:
        raise MalformedWorkbookError(
            f"tonight, stretch_scale: expected a number, got {shown(written)}"
        )
    if scale < 0:
        raise MalformedWorkbookError(
            f"tonight, stretch_scale: cannot be negative, got {shown(written)}"
        )
    return scale


def _row(
    item, place: str, number: int, allowed: tuple[str, ...], unit: str | None = None
) -> RawRow:
    where = f"{place}, row {number}"
    if unit is not None and isinstance(item, dict):
        other = UNIT_KEYS[SESSION if unit == WEEK else WEEK]
        if other in item:
            raise MalformedWorkbookError(
                f"{where}: this file's stretch_unit is {unit!r}, so a row's "
                f"number is {UNIT_KEYS[unit]!r}, not {other!r} — write "
                f"{UNIT_KEYS[unit]!r}, or switch the unit in the editor's "
                f"Settings to convert every row"
            )
    _check_object(item, where, allowed)
    name = _text(_required(item, "name", where), f"{where}, name")
    return RawRow(
        name=name,
        row=number,
        name_where=where,
        time_where=where,
        fields={
            key.replace("_", " "): RawCell(
                (
                    _duration(value, f"{where}, {key}")
                    if key in _DURATION_KEYS
                    else value
                ),
                f"{where}, {key}",
            )
            for key, value in item.items()
            if key != "name" and key not in _FLAG_KEYS
        },
        no_stretch_after=_flag(item, "no_stretch_after", where),
    )


def _flag(item: dict, key: str, where: str) -> bool:
    """A tick: ``true`` or ``false``, false when the field is absent."""
    value = item.get(key, False)
    if type(value) is not bool:
        raise MalformedWorkbookError(
            f"{where}, {key}: expected true or false, got {shown(value)}"
        )
    return value


def _rows(
    items, place: str, allowed: tuple[str, ...], unit: str | None = None
) -> tuple[RawRow, ...]:
    return tuple(
        _row(item, place, n, allowed, unit)
        for n, item in enumerate(_list(items, f"{place}, rows"), 1)
    )


def _lookup(items, place: str, allowed: tuple[str, ...]) -> RawLookup:
    return RawLookup(
        place=place,
        source=place,
        rejects_expressions=True,
        rows=_rows(items, place, allowed),
    )


def _block(
    item,
    kind: str,
    number: int,
    allowed: tuple[str, ...],
    frequency_rows: bool = False,
    unit: str | None = None,
) -> RawBlock:
    _check_object(item, f"{kind} {number}", _BLOCK_KEYS)
    heading = _text(_required(item, "name", f"{kind} {number}"), f"{kind} {number}")
    place = f"{kind} {heading!r}"
    return RawBlock(
        heading=heading,
        place=place,
        rows_place=place,
        empty_place=place,
        rows=_rows(_required(item, "rows", place), place, allowed, unit),
        frequency_rows=frequency_rows,
    )


def _blocks(
    document: dict,
    key: str,
    kind: str,
    allowed: tuple[str, ...],
    frequency_rows: bool = False,
    unit: str | None = None,
) -> tuple[RawBlock, ...]:
    blocks = tuple(
        _block(item, kind, n, allowed, frequency_rows, unit)
        for n, item in enumerate(_list(document.get(key, []), key), 1)
    )
    _reject_duplicate_names(blocks, key, kind)
    return blocks


def _reject_duplicate_names(blocks: tuple[RawBlock, ...], where: str, kind: str):
    seen: dict[str, int] = {}
    for n, block in enumerate(blocks, 1):
        key = normalize_name(block.heading)
        if key in seen:
            raise MalformedWorkbookError(
                f"{where}: two {kind}s share the name {block.heading!r} "
                f"({kind}s {seen[key]} and {n}) — names must be unique so "
                f"tonight's choice can select one"
            )
        seen[key] = n
